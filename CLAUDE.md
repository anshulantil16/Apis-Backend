# APIS Intranet — Backend

Django REST backend for the APIS India intranet. Several people work on this
repo from separate laptops, through separate Claude sessions. This file is how
those sessions stay in agreement, because it travels with git and each
machine's Claude memory does not.

**Keep it current.** When a change alters a contract other code depends on —
an auth scheme, a shared helper, a field everything reads — record it here in
the same commit. The other person's session has no other way to learn it.

## Branches

One branch per person — `dev_anshul`, `dev_rainy`, `dev_abhay`, `dev_sahil` —
plus `qa`, and they are all kept **identical**. Work lands on your own branch
and is then fast-forwarded onto the others, so they always point at the same
commit.

**Everyone commits as `anshulantil16 <anshul@apisindia.com>`** (one shared git
account), so **git authorship says nothing about who wrote a change** — the
branch it arrived on does. Abhay (GitHub `APIS2004`) joined on 30-12-2026;
`dev_abhay` is his.

`prod` is the exception and is never in that set: `qa` is merged into it when a
release is asked for, never the other way round.

## Running things

```bash
./venv/Scripts/python.exe manage.py test          # all of it
./venv/Scripts/python.exe manage.py test roompulse
```

Never `python3 manage.py` — the system Python has no Django.

## Migrations

Generate and commit them locally. **Never run `makemigrations` on a server:**
it writes files that are not in git and the next deploy conflicts with them.

`DEFAULT_AUTO_FIELD` is unset, so Django keeps proposing `id` field
alterations on `pms` and `roompulse`. That drift predates this work and is
deliberately left alone — do not bundle it into an unrelated deploy.

**Local is SQLite, QA and Live are MySQL, and they disagree about what is an
error.** A green test run here is not evidence a migration will apply there.
The ones that bite:

- **Narrowing a column** fails on MySQL if any existing row would be
  truncated — `(1265, "Data truncated for column ...")`. SQLite applies the
  same `ALTER` silently and keeps the long values. Clear or shorten the data
  in an earlier migration, then change the schema in the next one. Ordering
  these the other way round is what broke a QA deploy of
  `noticeboard.NewsItem.external_id`.
- **Indexed columns** cannot exceed MySQL's utf8mb4 key limit of 3072 bytes,
  i.e. 768 characters. SQLite has no such limit. If a value must be long and
  looked up, store a hash and index that.
- **A conditional `UniqueConstraint` is silently not created on MySQL.**
  `models.W036` says so during `migrate` and the migration applies anyway, so
  the index exists on a developer's SQLite and nowhere else -- `manpowerplan`
  shipped one and found out on QA. Express the exception with a nullable column
  instead (NULL is distinct to a unique index everywhere), never a `condition`.
- **Widening is always safe**; it is only shrinking that needs the two-step.

## The clock

`TIME_ZONE = 'Asia/Kolkata'`, `USE_TZ = True`. Datetimes are still stored in
UTC; what changed is what the server means by *now* and *today*.

Use `timezone.localtime()` / `timezone.localdate()`. **Never `datetime.now()`**
— that reads the host OS timezone, which on the QA server is UTC. The live
room grid did exactly that and ran 5.5 hours away from the times people had
typed in: a 10:00 meeting marked the room occupied at 15:30 IST.

## Freeing a room early

A room's status is derived from the clock on every request — nothing stores
"occupied", and a meeting frees its room by itself at its end time.

An admin can also end one early. `BookingRequest.released_at` records the
moment; `end_time` is left as booked, because the meeting did happen and for
how long it was booked is part of the record. Everything asking "is this room
in use?" goes through `status.effective_end()`, which is what makes a release
free the room both on the grid and for the next person trying to book that
slot. Cancelling is the different case — the meeting never happened.

## Help Desk (`roompulse/`) — identity

**The product is called Help Desk.** It was AdminPulse, and before that
RoomPulse. Every string a user reads — including the OTP email — says Help
Desk. The internal names deliberately do not: the Django app label
`roompulse` and every table it owns, the `/api/roompulse/` routes, the
`X-AdminPulse-Session` header, and `RoomPulseLoginView`. Renaming the app
label would rewrite live QA and Live tables for no visible gain, so it stays.

A user's access to the tool is granted by `accounts.AppKey.HELPDESK`
(`'helpdesk'`), which the frontend checks by that exact string. It used to be
`'roompulse'`; migration `accounts/0007` rewrote the existing grants.

**An `email` in a request body is data about the request. It is never a claim
about who is making it.**

Sign-in mints a token (`auth.issue_session`) held in the database cache; the
client returns it in the `X-AdminPulse-Session` header, and `perms.actor_role`
resolves the caller from that alone.

It did not always work this way. Every endpoint used to read an `email` out of
the request and believe it, so the OTP bought nothing: anyone could approve
tickets, grant themselves Admin, or call `/reset/` — which deletes every
ticket, booking and employee — by sending the super admin's address, which is
a constant in `views/auth.py`.

### One sign-in, two doors

Help Desk is a tile on the intranet dashboard, and opening it used to mean
signing in a second time — a second address, a second mailed code, for
somebody the portal had identified a moment earlier.

`auth.session_email` now accepts **either**: Help Desk's own token first, and
failing that the intranet's `Authorization: Bearer` session
(`auth.portal_session_email`). Two rules make that safe, and both must hold
for anything added here:

- **The role is never read from the portal.** It still comes from
  `resolve_role` — the super admin constant, then the `AdminUser` roster, then
  the directory — so the same person has the same rights whichever door they
  came through. The portal has no notion of IT Support; reading a role off it
  would quietly drop somebody off their own queue.
- **The portal session is accepted only from somebody granted
  `AppKey.HELPDESK`.** Ignoring the grant would make Help Desk the one tool
  whose grant meant nothing. Anyone without it still has the OTP screen, so
  nobody loses access — they just do not get in on an ungranted tile.

**Where a browser carries both and they disagree, the intranet wins.** This
was the other way round at first -- the Help Desk token was the more specific
claim -- and it was wrong on a shared laptop, which is most of the plants. A
Help Desk sign-in lives in the browser for twelve hours, so the next person
signed in to the dashboard as themselves and Help Desk still answered as
whoever had used the machine before: their name, their tickets, their queue,
and anything raised going out under their name. The dashboard session is the
one the page is being opened inside and the one proven most recently, so a
Help Desk token naming somebody else is a leftover and is ignored.

Identity is settled by `auth.portal_identity` **before** the Help Desk grant
is consulted. Somebody on the dashboard without that grant, on a machine
carrying a colleague's leftover session, is asked to sign in -- never handed
the colleague. Checking the grant first would get exactly the case this is
about wrong.

`portal_identity` returns `''` for a request with no `META`: Ask APIS answers
a stand-in request (`assistant._as_request`), and looking for an intranet
session must not be how an endpoint 500s.

The frontend reconciles on every open rather than only when no session exists
-- see `ensureSession` in `HelpDeskShared.tsx`.

**Every Help Desk view inherits `HelpDeskAPIView` (`roompulse/api_base.py`),
not `APIView`.** It turns DRF's authentication off for these endpoints.
SimpleJWT is the project default and parses the Authorization header as a
JWT; an intranet session token is opaque, so SimpleJWT rejected it with 401
before any Help Desk code ran — a good session looking exactly like a refused
one. A new view subclassing `APIView` directly will work on the OTP path and
fail only for people arriving from the dashboard, which is the harder bug to
see. Authentication off is not access control off: the view must still call
`require_signed_in` or `require_role`.

When adding an AdminPulse endpoint:

- subclass `HelpDeskAPIView`, never `APIView`
- `require_signed_in(request)` for anything that reads someone's data
- `require_role(request, 'it_support', 'super_admin')` for privileged actions
- take the actor from `actor_role(request)`, never from `request.data`
- an employee sees only their own rows; only staff roles see everyone's

## Goal Setting (`goalsetting/`) — roles are relative

**Nobody is "a manager" in the abstract — they are the manager OF someone.**
`EmployeeProfile.user_type` is a label from the upload sheet; it is not your
role on the sheet in front of you. On your own goal sheet you are the
employee, whatever your user_type says.

`views.plan_roles(actor_id, employee)` works out every role an actor holds in
relation to one sheet, and `acting_role(roles, status)` picks the one that
holds the pen at the current stage. Views take the role from those, never from
a `role` field in the request. Reading it off user_type is what stopped every
manager and HOD in the company from filling in their own goals: their own
draft was "with the employee" while they were "a manager".

Identity comes from `session.py` — a token minted at OTP verification and
returned in the `X-GoalSetting-Session` header. Before that, every endpoint
took the caller's word for who they were, and `/reset/`, which deletes every
goal sheet and every version of it, was open to anyone with the URL. Guard new
admin endpoints with `require_admin(request)`.

`services.route_after()` sends a hand-off past reviewers who are not really
there — no manager on file, an id naming nobody, someone who has left. Without
it a sheet lands at a stage nobody can act at and only the admin can free it.

### Its people come from the directory now

`goalsetting/directory.py` fills `EmployeeProfile` from `accounts.PortalUser`,
the same way Help Desk does, instead of an admin uploading a spreadsheet of
people the intranet already knows. `POST /api/goalsetting/employees/sync/`,
admin only. The upload and the template stay, for somebody HRMS has not heard
of yet.

`EmployeeProfile.source` is `manual` or `directory` and decides what a sync
may touch. **A manual row is never modified or deactivated** — people are
added by hand precisely because they are not in HRMS. A directory row whose
person has left is marked inactive, never deleted: their name is on goal
sheets, versions and the activity trail.

Measured against the live tenant on 25-11-2026, 697 current employees:

- **The reporting manager is clean.** It arrives as `(CODE)NAME`, so the code
  is explicit — 634 of 697 carry one and every one of those points at somebody
  who currently works here. Six people are listed as their own manager; those
  are blanked, because a sheet that routes to its own owner can never be
  signed off.
- **The HOD is a bare NAME with no code**, so it has to be matched back by
  name. Of 20 distinct HOD names, 9 match exactly one person, 2 are ambiguous
  (two "Sunil Kumar"s) and 9 match nobody because of how they are spelt —
  "PANKAJ TRIPATHII", "Rahul Dutta Sharma", "Irshad Alam" and "Ershad Alam"
  for one man. That covers 562 of the 637 people who have an HOD at all.

**The unmatched names are reported, never guessed.** The matching is exact on
letters only (`_norm`) — not fuzzy — and the sync returns `unresolved_hods`
for the admin screen to show. A fuzzy match that is wrong does not look wrong:
it routes somebody's goals to the wrong head of department, who approves them.
Fixing the spelling in HRMS fixes every tool at once.

`user_type` is derived, not read: an HOD is somebody named as one, a manager
is somebody who has reports. **An existing `admin` is never downgraded** — that
grant was made inside this tool and the directory knows nothing about it.

`zone` and `subzone` are left alone. HRMS has no such column; they only ever
came from the sheet.

## The Super Admin's overview

`views/overview.py` is one call answering three questions: what is waiting on
somebody (with how long the oldest has waited), what is happening right now,
and whether the setup itself is broken — nobody assigned to a queue, no rooms,
an empty or stale directory. All of it was visible somewhere already across
five tabs, which is fine for doing a job and useless for noticing one.

Anything actionable carries the number that makes it actionable: a queue's
depth means little, `oldest_days` and `stale` are what someone acts on.

## Only people who currently work here are synced

`accounts.PortalUser` is itself active-only at source: `sync_employees` asks
HRMS with `EmpStatus: Active` (`ACTIVE_ONLY`), which is also what stops a
rehired person arriving twice under two codes. People who then leave are kept
and marked `is_active=False`, never deleted, because their name is on tickets,
goal sheets and work done for them.

**Every tool that copies the directory into its own master takes active people
only.** `tada.sync.sync_from_master`, `roompulse.directory.sync_from_directory`
and `goalsetting.directory.sync_from_directory` all default
`only_active=True`. Copying leavers in gave every people-picker and every
count a tail of ex-employees nobody can assign anything to.

Somebody who leaves is still deactivated rather than deleted: they stop
arriving in the sync, so the pass at the end of each one no longer sees them
and marks the local row inactive — the same outcome by a shorter route.

**Attendance is the deliberate exception.** `attendance.views._directory()`
reads `PortalUser.objects.all()`, because it only joins department, location
and manager onto rows that already exist in the HRMS attendance feed, and a
person who left on the 10th still has real punches on the 1st. Checked on
25-11-2026: the attendance feed returns no leavers anyway — 696 rows for one
day against 697 current staff — so there is nothing to filter. What it does
carry is a couple of `CAND-` codes and one `TEST`, which are marked
`offDirectory` and are not worth excluding by name.

## The employee master comes from the directory

`accounts.PortalUser` is the company directory, synced from HRMS. AdminPulse
pulls from it (`roompulse/directory.py`) instead of holding a second copy
uploaded from a spreadsheet — two copies disagreed the moment either changed.

`Employee.source` is `directory` or `manual`. A sync refreshes the first,
marks leavers inactive (never deletes — their name is on tickets), and **never
touches the second**: people are added by hand precisely because they are not
in HRMS, so a sync can never bring them back.

`resolve_role` treats somebody as an employee if they are **on the directory**,
falling back to the `@apisindia.com` domain. The domain alone was the rule, and
it shut out most of the company: only about a quarter of people have a company
address, the rest having the personal ones HRMS holds.

Who resolves Admin vs IT tickets stays `AdminUser`, set by the super admin.
A sync mirrors it onto `Employee.role` for display but never changes it.

## Tickets are a record

`SupportTicket.reviewed_by` / `reviewed_at` hold only the **most recent**
review. The trail lives in `TicketEvent` — append-only, one row per
transition, with actor and timestamp. Write to it through `_log()` in
`views/tickets.py` whenever a ticket's status changes; nothing updates or
deletes an event.

Not all work arrives as a ticket. `SupportTicket.origin` is `requested` or
`logged` — the second is a job IT or Admin did that nobody raised a ticket
for, recorded so the monthly count is the real one. It lives in the same table
so "what did IT do in September" stays one query; a report assembled from two
tables drifts the first time a field is added to one of them.

`performed_by_email` / `performed_on` are what a report groups by, set when a
ticket is closed and when a job is logged. `performed_on` is the day the work
happened, not the row's timestamp — closing a logged job must never move it,
or a Friday job written up on Monday lands in the wrong month.

`worktime.py` owns how long a job took and how much of it was outside office
hours (09:30–18:30, and all of Saturday and Sunday). After-hours time is
computed from the window worked, never claimed: "ninety minutes" reads the
same whether it was a Tuesday afternoon or 23:00–00:30 bringing a server back.
A job with no window recorded contributes nothing rather than counting as
zero — silent is not the same as inside hours.

Anything that counts tickets has to say which kind it means. Analytics counts
demand, so it excludes `logged`; the work report counts output, so it includes
both and reports the split.

Attachments are allowlisted by extension (`ALLOWED_ATTACHMENT_EXTS`) because
they are served back from `MEDIA_URL` — an `.html` or `.svg` attachment is a
script on our own origin.

## Help Desk tells people what happened (`roompulse/notify.py`)

Every step a ticket, item request or room booking takes sends **one short
plain-text email to the one side that did not take it**. Approving mails the
requester, not the approver; the requester withdrawing their own ticket mails
the desk, not themselves. Raising something sends two: work to the person it
was addressed to, an acknowledgement to the person who raised it.

Work logged after the fact (`origin='logged'`) sends nothing — nobody is
waiting on it, and it is the one thing that would arrive every day.

Two rules when adding a step:

- Call `notify.moved(kind, obj, action, actor_email, remarks)` **after** the
  save and the `_log()`, never before. A mail about a step that then fails to
  commit is worse than no mail.
- Add the wording to `OWN` (what the requester is told) — and to `DESK` only
  if the requester can be the one who takes that step. An action with no
  entry in either sends nothing, silently and by design.

`_safe` wraps every entry point and the send goes on a thread over SMTP, so a
mail server that is down or slow cannot fail or stall a ticket action. That is
the contract: **Help Desk does not depend on Gmail being up.**

`PORTAL_BASE_URL` in `.env` is the link at the foot of each mail, and it is
the intranet's **front door only**: the frontend has no router — which tool is
open is React state, not a path — so a deep link would land on nothing. Unset,
the line is left out rather than guessed: QA and Live are different hosts and a
mail pointing at the wrong one is worse than no link at all. Sender is the same
account the sign-in code comes from.

## Attendance photos are checked on the server (`user_management/photo_check.py`)

The field attendance tool flags punch-in photos that are black, blown out,
featureless, or appear to have nobody in them. **It is on the server because
it cannot be anywhere else:** reading a photo's pixels out of a canvas needs
the host serving it to send `Access-Control-Allow-Origin`, and BIZOM's does
not — the image displays in an `<img>` and is unreadable to every line of
code on the page.

It measures brightness, detail and skin-tone share. Brightness and detail are
solid. **The skin share is a hint and must stay labelled as one** — it is a
colour range, not a face detector, and a mask, gloves, coloured light or a
dark room all push it down on a photo of a present human being. It reports
`no_person` ("may not be a person"), never an accusation. Detail is measured
across the colour channels as well as luma, because two colours can share a
brightness almost exactly and a luma-only test calls a picture full of things
a flat grey card.

**`url_problem()` is load-bearing.** This endpoint fetches URLs out of a
spreadsheet column, which is an SSRF hole done naively — `http://127.0.0.1:8000/`
in that column would have the server fetch its own API and hand back the
answer. Every URL and every redirect hop is resolved and every address it
answers with must be public. Do not relax it to a host-name match: a name
somebody else controls can point at 127.0.0.1.

`/photo-thumbs/` is the same fetcher re-encoding each photo to a ~96px JPEG
data URI, for the shareable JPG sheets the frontend draws. Same reason it is
server-side: a BIZOM-hosted image drawn onto a canvas taints it and `toBlob`
then refuses, so the sheet is not produced at all. A data URI has no origin.
A photo it cannot fetch is simply absent from the answer — one grey square on
a sheet, not a failed download.

Verdicts are cached for a day by URL hash; `unreadable` is deliberately not
cached, because a host being down is not a fact about the photo.

## Analytics is windowed

`views/analytics.py` measures everything over `?days=` (default 30) and also
returns all-time `totals`. Anything added to the report needs both, or a quiet
period is indistinguishable from an empty system and the dashboard looks
broken. It covers bookings, item requests **and** tickets — the helpdesk was
missing from it at first, which is most of what people actually use.

## Confidential vacancies

`Vacancy.confidential` marks a position being filled quietly. Such rows are
**never** in the ordinary `GET /api/vacancies/` — for anyone, superadmin
included — because that list feeds the dashboard card and the referral form's
position dropdown. `Vacancy.published()` excludes them too. They are read
through `?scope=confidential`, which answers only superadmins and people with
`PortalUser.can_view_confidential_vacancies` (granted in the Admin Console;
`sees_confidential_vacancies` is the one check). Adding one is approved on
creation, and anyone with the grant may close or reopen one; everything else
about vacancies stays superadmin-only.

## Dashboard content goes through one gate

Anything a person can put on the intranet home page — a vacancy, a wall photo,
an announcement, a referral, a Daily News story — inherits
`accounts.moderation.ModeratedContent` and **starts PENDING**. Nothing reaches
the dashboard until a superadmin approves it, and every create, edit, approve,
reject and delete is written to `ActivityLog`.

Two rules when adding another kind:

- Filter with the model's `published()` classmethod, never by hand. A view that
  builds its own filter is how a pending row reaches the home page.
- Add one line to `CONTENT_TYPES` in `accounts/views_moderation.py` and the
  approval console picks it up — there is nothing else to wire.

A superadmin's own submission is auto-approved: they are the approving
authority, so queueing work for themselves adds a step without adding control.
The activity log still records that they created it.

Content that is a file but not an image (a PDF, a spreadsheet) overrides
`moderation_link()` instead of `moderation_preview()`; the console shows it as
"Open file". A reviewer approving a document they cannot open is not reviewing
it.

## Policies & Guidelines (`policies.PolicyDocument`)

One table for SOPs, manual policies, templates, work instructions and formats;
`category` holds the label the page shows, and must match `CATEGORY_LABELS` in
the frontend's `PoliciesPage.tsx`. It goes through the moderation gate above.

- The uploader can delete their own document (the "added by accident" case);
  a superadmin can delete any. `PolicyDocument.can_delete` is the one rule.
- Files are allowlisted by extension **and** checked against their opening
  bytes (`MAGIC_FOR_EXT`) — they are served from `MEDIA_URL` on our origin.
- `doc_approved_by` / `doc_reviewed_by` are who signed the document off in the
  business. They are not `reviewed_by`, the superadmin who let it onto the
  intranet.
- The 11 PDFs in the frontend's `public/Policies/` are part of the build and
  are not rows here. A superadmin can still take one off the page: that
  writes a `BuiltInRemoval` (filename, who, when) and the page hides it.
  Delete that row in Django admin to put the policy back.

## The holiday list (`noticeboard.Holiday`) - one migration per circular

The signed HR circular is transcribed into a data migration and nothing else
reads a year from code: 2026 is `0002_seed_holiday_circular`, 2027 is
`0011_seed_holidays_2027`. The dashboard card and Ask APIS both read
`GET /api/noticeboard/holidays/` and filter to dates from today onward, so a
new year appears on its own as the old one runs out - **there is no frontend
release in adding a year.**

- **The check worth making is the circular's own total.** Every column of the
  sheet totals 13 days; `seed()` asserts 13 per zone before it writes
  anything, so a slip in a hand transcription refuses to apply rather than
  quietly shortening one state's year.
- **Seeding is `get_or_create` on (zone, date, name)**, the same three fields
  as the model's unique constraint, so re-running it or applying it where an
  admin has already typed a day in adds nothing twice.
- **A past year is never deleted.** The reverse of 0011 drops 2027 only.
- **The zones changed shape in 2027 and may again.** Head office became its
  own column (`ho`) - it shares neither 15 January nor 1 May with the northern
  states - and Bihar and Jharkhand merged into one column but stay two zones,
  both given that column's days. 0011 updates `label` and `sort_order` on the
  zones that were already there, so the picker matches the current circular.
- Attendance does **not** read this table. Its holidays come per employee from
  Pocket HRMS (`hrms.holidays(year)`), so nothing here changes who is marked
  absent.

## Daily News (`noticeboard.NewsItem`)

The strip under Your Tools. Stories about the market APIS sells into — APIs,
food APIs, nutraceuticals, honey — and about the company. Not the same thing as
the frontend's `WHATS_NEW`, which is news about the intranet's own tools and
ships with a build.

- `published_on` is the day the story is *about*, not the day it was typed —
  otherwise the strip claims a week-old piece broke this morning.
- A picture is either an upload (ours, keeps working) or `image_url`
  (someone else's, can rot). `_news()` resolves the two to one field and the
  card falls back to a plain tile when the link dies.
- `GET` returns the newest 12; `?scope=all` returns everything, which is what
  "View all" and the console ask for.

Feeds (`NewsSource`, `newsfeed.py`) fill it on a schedule, run by
`manage.py fetch_news` from cron -- a management command, not Celery, for the
reason spelled out in `accounts/management/commands/sync_hrms.py`.

- **The two seeded feeds publish straight to the dashboard** (`auto_publish`),
  decided after the queue was built and used: one that fills every morning gets
  bulk-approved unread within a fortnight, so it is a gate in name only and a
  chore as well. A source added later still starts off needing approval -- the
  switch is per source, not global.
- What makes that safe is the lifecycle, not vigilance. `NewsItem.for_strip()`
  shows only what is approved, unexpired and newer than `STRIP_MAX_AGE_DAYS`
  (pinned bypasses it), so the strip empties itself. `purge_old()` runs at the
  end of every fetch and deletes fetched rows past `PURGE_AFTER_DAYS`;
  hand-written and pinned rows are never purged.
- **The window is two days: today and yesterday.** It was a month, and a month
  produced a console full of 44-, 62- and 87-day-old stories under the words
  "latest updates". The three constants are now one chain --
  `STRIP_MAX_AGE_DAYS = 2`, `PURGE_AFTER_DAYS = STRIP_MAX_AGE_DAYS + 1`,
  `STALE_AFTER_DAYS = STRIP_MAX_AGE_DAYS` -- so widening the strip later is
  one edit and the other two cannot be left behind. The spare purge day is a
  margin so an evening run never deletes something still inside the window.
- `NewsSource.window_days()` caps a feed's stored `max_age_days` at the strip
  window. Capped in code rather than rewritten into the rows: the per-feed
  preference survives, and no existing source row had to be edited for the
  change to take (it is not exposed in the console either way).
- `purge_old()` matches on `source_ref` **or** a non-blank `external_id`.
  `source_ref` is SET_NULL, so deleting a noisy feed used to leave its stories
  behind as orphans nothing would ever clean up. Only the fetcher writes
  `external_id`, so it still identifies them once the feed is gone.
- `fetch_news` purges even when every source is switched off, which is exactly
  when old stories would otherwise sit on the dashboard forever.
- Nothing unapproved ever reaches the strip, for anyone, superadmin included.
  The console reads `?scope=all`; the dashboard reads the strip.
- Google ranks by relevance, not date, so `resolved_url()` appends `when:Nd`
  from `window_days()`. Without it a narrow query answers with its best matches
  going back years -- one real query returned results from 2013.
- **Never truncate a feed link.** Google News article links are opaque encoded
  ids: in one real feed 13 of 39 were over 500 characters and the longest was
  824. A clipped link is not a shorter link, it is a broken one -- Google
  answers it with "400, malformed". `source_url`/`image_url` are 2000.
- `external_id` is a SHA-256 of the feed's id, not the id itself. It is
  indexed, and MySQL's utf8mb4 limit is 3072 bytes, so a column wide enough for
  the raw id could carry no index at all.
- Junk titles are judged on the *final* headline. Google appends
  " - The Publisher" to every title, so a placeholder arrives as
  "BlogDescription - PIB" and passes a check made before the suffix is stripped.
- A source stops fetching at `BACKLOG_LIMIT` unreviewed stories and records
  that as `paused`, not `failed` -- nothing is broken.

## SalesIQ (`sales/`) — the two primary files

`Primary sales data.xlsx` has two sheets that describe the same business
differently, and the difference matters:

- **PRI SALES DUMP** — live ERP extract, **rupees**, line level, all channels.
  Only the month it was taken in, plus trailing credit notes.
- **YTD,AOP vs.ACH** — monthly review sheet, **lakhs**, general trade only,
  but two full financial years.

So: revenue is elected **per month** (`models.sync_actual_source`), the review
sheet's figures are scaled by 100,000, and achievement is compared only over
months that have both a plan and a result (`filters.comparable_window`). The
financial year runs **April to March**.

`measured_amount` is each row's own figure and is never overwritten;
`net_amount` is the elected one and is zero when the other source owns that
month.

Sanity check against the real file: revenue ₹274 Cr, plan ₹319 Cr, achievement
73%. An achievement in the thousands of percent means the lakhs scaling broke.

## Servers

QA only. **Never touch PROD** — it is live with real users.

- QA: `http://103.205.66.45:8080`, code at `/var/www/html/apis-qa/backend`
- Gunicorn is a systemd service: `sudo systemctl restart apis-gunicorn-qa.service`
- git on the server needs `sudo`
- QA is MySQL, not SQLite

Deploy steps are in the shared deployment notes; pull and build as **separate
commands**, never chained with `&&` — a failed fetch silently skips the rest
while everything downstream still looks fine.

## Policies & Guidelines — everything is a PDF

Uploads to `policies/` are stored as PDF only. Word / Excel / PowerPoint are
converted on upload by LibreOffice headless (`policies/pdf_convert.py`), so
**LibreOffice must be installed on QA and Live**
(`sudo apt install libreoffice-core libreoffice-writer libreoffice-calc libreoffice-impress`).
Without it, non-PDF uploads are refused with "save it as a PDF" — never
stored as-is. `original_name` keeps the name of the file that was sent.
Documents filed before this change: `manage.py convert_policies_to_pdf`
(`--dry-run` first).

## Help Desk escalation (`roompulse/overdue.py`) — a name is not an identity

Requests not resolved in 2 working days are shown to the person one step
above whoever is handling them. Nothing is stored; the list is computed per
request, so an item drops off the moment it is resolved. Working days skip
**Sundays only** — Saturday is a working day here.

`ESCALATION` is written in terms of people's **names**, because that is how
the rungs were given to us. `same_person()` matches them loosely on purpose —
HRMS carries middle names the roster does not, so "Devender Kumar" has to
match "Devender Kumar Singh".

**That tolerance means one roster name can match two different people, and it
did.** The live directory holds both `PRAVEEN SHARMA` and `Praveen Kumar
Sharma`; the roster says "Praveen Sharma" and matched them both, so the wrong
Praveen was shown every overdue Plant IT ticket and admin request. Measured
against a 664-row copy of the directory. `Kunal Parewa` matched **nobody**, so
that rung escalated to no one at all and did it silently.

So two rules, and neither is optional:

- **Who may see a request is decided on an email address, never a name.**
  `owner_email()` resolves a roster name to exactly one address and returns
  `''` if it matches nobody **or several**; `overdue()` then compares
  addresses. A spelling can never widen who reads somebody's request.
- **It fails closed, and says so.** An ambiguous rung tells nobody, which
  would be a silent outage, so `escalation_problems()` reports every rung
  that matches nobody or several — with the addresses — and
  `views/overview.py` appends it to the Super Admin's problems list.

The real remedy is now to pick the person's manager under **Help Desk →
Manage** (`AdminUser.manager_email`, super admin only, chosen from the
directory). That is an address, so it bypasses the name matching entirely;
the `ESCALATION` table is only the fallback for anyone with no pick.

**A reported problem must be one the reader can clear.** A rung whose handler
has a picked manager is therefore not reported — it is not in use — while a
rung even one handler still falls back to is. Without that, the overview told
an admin to pick a manager they had already picked, and a problems list that
cannot be emptied is one nobody reads.

**A manager picked under Help Desk → Manage beats all of this.**
`AdminUser.manager_email` (migration 0025) is set by the Super Admin from the
directory, so it is an address from the start and no name is matched. Blank
falls back to `ESCALATION`. It is also the fix for a rung that matches nobody
or several, which is why `escalation_problems()` suggests it.

Anything else keyed on a person's name owes itself the same question: what
happens when two people answer to it? Goal Setting reached the same
conclusion from two "Sunil Kumar"s and chose to report rather than guess.

## CTC Calculator (`ctc/`) — Gross decides ESI, so anything moving Gross matters

Gift Reimbursement is answered Yes / No per candidate (`columns.GIFT_COLUMN`),
for cadres D, C and M at **any** CTC — not only above the Rs 12 lakh the other
reimbursements need. **Blank means Yes**, so a sheet filled in before the
column existed produces exactly the figures it did before.

Answering No does not reduce the package: the Rs 1,250 a month stays in the
salary and lands in Special Allowance. Basic is set from the CTC, so Basic
does not move and **Employer PF does not change** — it is 12% of Basic.

**But Special Allowance is part of Gross Salary, and ESI is decided on gross.**
So declining the gift raises gross by Rs 1,250 a month, and in a band of
roughly **Rs 3.06–3.29 lakh CTC** that carries a candidate over the Rs 21,000
ESI limit: they come off ESI and onto Mediclaim purely by answering No.
Measured on the live settings (ESI limit 21,000, PF ceiling 25,000).

That arithmetic is correct and it is nobody's intention, so:

- The money is **left alone**. Whether losing ESI cover is an acceptable
  trade is a P & C policy question, not something this function should decide.
  **P & C have not been asked yet.**
- It is **never silent**. `calculate()` emits a note naming the lost ESI and
  saying that keeping the gift would have kept it. Two tests pin this — one
  that the note appears inside the band, one that it does *not* appear well
  clear of the limit on either side, because a warning on every offer is a
  warning nobody reads.

Anything else added to Gross Earnings needs the same thought: check what it
does at the ESI limit before assuming it only adds a row.

**In-hand = Gross Earnings - PF - employee ESI.** Employee ESI is
`rules.EMPLOYEE_ESI_PERCENT` (0.75%) of Gross Salary, rounded **up** to the
rupee as ESIC does, **for the Plant category only**
(`rules.EMPLOYEE_ESI_CATEGORIES`; HO and Sales in-hand stays Gross Earnings
- PF, by request) and only where ESI applies (Gross up to the ESI limit);
above it, it is 0. It is deducted from pay, not part of the CTC, so it moves
`takeHome` / `takeHomeAnnual` (screen, list and PDF) and nothing else.
`employeeEsi` is on the breakdown for the screen to show.

## Medical Insurance (`insurance/`) — we are the partner, not the portal

The insurer's "SSO Auto Login — Partner Integration Guide v1.0" describes
**one** thing: a redirect that signs an employee in to the insurer's own
Employee Portal. We encrypt the person's details with a shared secret and
send their browser to `/sso/login/<token>`.

**There is no data API in that document.** No endpoint returns the e-card,
the sum insured, the members covered or a claim's status. So the intranet
cannot render any of it — this tool takes a person to the insurer's page and
holds no medical information of its own. If those details are ever to appear
inside the intranet, that is a second, separate ask of the insurer.

- `sso.make_token()` is AES-256-GCM, key = `SHA256(secret)`, fresh 12-byte IV
  every call, full 16-byte tag, `b64url(iv).b64url(ct).b64url(tag)` with the
  padding stripped. `AESGCM.encrypt` appends the tag to the ciphertext, which
  is NOT the shape the insurer wants — it is split back off.
- **The secret never leaves this process.** Anyone holding it can mint a
  token for any employee's address and read that person's medical records, so
  there is no endpoint here that takes an employee id: a token is minted for
  the caller's own session and nothing else.
- Unset `INSURANCE_SSO_SECRET` / `INSURANCE_SSO_BASE_URL` means the tool
  reports itself as not connected. It never mints a token nobody can decrypt.
- Section 3 allows the employee code when a person has no email, which is the
  ~50 directory entries HRMS has no address for, so both are always sent.
- `INSURANCE_SSO_EMPLOYEE_ID_FIELD` exists because the guide writes that one
  field as prose ("Employee ID") while writing the rest as identifiers — its
  real spelling is not actually pinned down and needs confirming with the
  insurer. Settable so that is an `.env` change, not a release.
- A launch is written to `ActivityLog`; **the URL is not**, because it carries
  the token and section 10 says not to log it.
- **How to read their responses** — the single most useful thing learned,
  from sending nine variants to the live endpoint on 23-11-2026:

  | Response | Means |
  |---|---|
  | bare HTTP 500 | **the key is wrong.** Decryption threw and their app did not catch it. Nothing in the payload causes this. |
  | their SSO error page | **the key is right.** It decrypted, parsed and passed their checks — whatever the page says is a real answer about the data. |

  Three wrong-key variants (raw secret as key, SHA of the lowercased secret,
  SHA of the secret's hex string) all returned 500. Six variants carrying
  SHA-256 of the secret **as issued** all reached the error page, differing
  in field names, timestamp format and destination. So the key derivation is
  confirmed, and their parser is far more forgiving about the payload than
  the document suggests — `employee_id`, `employeeId` and `Employee ID` all
  got through, as did both timestamp formats and an absent destination.
- `INSURANCE_SSO_TIMESTAMP` is **`iso`**, and that is not a preference.
  Their section 3 says "Use a Unix timestamp in seconds" and offers ISO as
  merely also accepted; the live endpoint does the opposite — an integer
  returns a bare HTTP 500, the identical payload with an ISO string reaches
  their own SSO error page. **Shipped as `unix` on the strength of the
  document and it 500'd in production within the hour.** Trust the endpoint.
  UTC is correct and needs no IST shift — their 180-minute check passes and
  section 8 validates it *before* the email.
- `INSURANCE_SSO_ALWAYS_SEND_CODE` is now **on**: the variants that reached
  their error page all carried the code beside the email, so the extra key is
  demonstrably not what their parser objects to. Whether they *read* it is
  still untested — that needs one of the ~50 people with no email.
- `cryptography` is now named in `requirements.txt`. It was already installed
  on both servers as somebody else's transitive dependency — an accident that
  would take this tool down with an ImportError the day pip resolved
  differently.

## Attendance (`attendance/`) — live from Pocket HRMS

`GetAttendanceAPI`, read on demand for a date or a range. A separate tool from
the Data Extractor, with its own grant (`AppKey.ATTENDANCE`), because it
carries every employee's working hours for any day with nobody exporting
anything first.

Everything below was confirmed against the live tenant on 19-11-2026 by
fetching 01/11–10/11 (718 employees, 7,180 rows). The vendor's document is
right about the shape and wrong or silent about most of this:

- **Dates go in as `yyyy-MM-dd` and come back as `dd/MM/yyyy`.** Nothing warns
  you; `_iso()` handles the asymmetry.
- **The range limit is 31 days inclusive, not the documented 30.**
  `01/10 → 01/11` is refused; `02/10 → 01/11` is fine. Longer spans are split
  by `windows()` and stitched.
- **`InTime` and `OutTime` can be the literal word `Unswiped`** — 649 out of
  7,180 in ten days. It is a punch that was never made, not a time, and
  `TotalWorkingHrs` is `-` on those rows. **No duration is derived from one**;
  `workedMins` stays `None` rather than being guessed, for the same reason
  BIZOM's 23:59 auto-close is not counted as a fifteen-hour day.
- **`-` is the empty value for every field.**
- `EarlyTime` / `LateTime` are **durations against that employee's own shift**,
  not clock times. `LateTime: 00:25` is twenty-five minutes late.
- `TotalWorkingHrs` is the raw punch-to-punch span (seen up to 16:07);
  `NormalWorkingHours` is that capped at the shift (never above 08:00). They
  answer different questions and both are kept.
- **`OTHours` was `-` on all 7,180 rows** — this tenant does not compute
  overtime. `overtimeTracked: false` is returned so no screen draws a column
  of dashes.
- **A row exists for every employee on every date, future dates included** —
  a future range answers 200 with a full set of blanks. So `noRecord` means
  "nothing recorded", **not** absent. THIS feed has no leave, week-off or
  holiday column; the day-detail feed below does, and is merged onto it.
- The feed has **no location, department or manager**, so "Delhi HO" is
  impossible to ask of this API. Those are joined on from `accounts.PortalUser`
  by employee code in `views.py`, and a code not on the directory is marked
  `offDirectory` rather than dropped (candidate codes appear in the feed).

**Two different "late" numbers, on purpose.** `late` is HRMS against the
person's shift; `afterCutoff` is an in-punch later than
`ATTENDANCE_LATE_CUTOFF` (11:00, strict `>`) on the clock. On one real
two-day sample they were 502 and 49. Do not collapse them — they answer
different questions and the screen says so next to the figures.

A fetch is cached ten minutes by range (`?refresh=1` bypasses). 31 days of
the whole company is ~22,000 rows and ~6 MB.

### "Delhi HO" is an employee code, not a location

The Attendance tool opens scoped to head office, and that scope is
`ATTENDANCE_HO_CODE_PREFIX` (`HO`) matched against the employee code —
**not** `PortalUser.location`. Checked on 20-11-2026:

- 83 people carry an `HO` code
- only **40** of them have location `DELHI-HO`
- the rest are `DELHI` (13), **blank (29)** and one `DEOGHAR`
- and location `DELHI` is mostly **field sales** — 20 of its 33 are `SL` codes

So filtering on the location column would hide half of head office and add
twenty people who have never sat in it. If HR ever fills the location column
in properly this can be revisited; until then the code prefix is the only
thing right for all 83. One record is coded lower-case `ho`, so the match is
case-insensitive.

## The day-detail feed (`GetAttendance`) — what the day WAS

A **second** Pocket HRMS endpoint, fetched alongside `GetAttendanceAPI` and
merged onto it by `(employee code, date)`. Both are free, both cap at 31 days
(their document says 30 for both and is wrong about both), and **neither is a
superset of the other**, which is why both are read:

| | carries |
|---|---|
| `GetAttendanceAPI` | name, designation, grade, `EarlyTime`, `LateTime`, `NormalWorkingHours` |
| `GetAttendance` | `Status`, `ApplyType`, shift, remarks, leave balance, reporting manager, check-in place |

Confirmed against the live tenant on 26-11-2026 over 9,732 rows (20–25/11 and
05–12/11, the second window chosen for its three different holidays). The
vendor's own summary of this endpoint is wrong in two ways that matter:

- **`Status` is a SET, slash-joined.** `Present/Week Off/Holiday` is one
  value. Exactly five tokens appear — Present, Absent, Holiday, Week Off,
  **Punch Invalid** — and `Punch Invalid` is not in their documentation at
  all, while several statuses that are (Leave, Half Day, On Duty, WFH) do not
  exist. Parse it with `status_tokens()`, never compare it whole.
- **`Status` NEVER says "Leave".** Somebody on approved full-day leave reads
  `Absent`. The ONLY thing marking it as leave is `ApplyType`. A screen
  reading `Status` alone reports people on sanctioned leave as absent, which
  is how somebody gets asked where they were.

The rest, all load-bearing:

- **Holidays are already resolved per employee**, which supersedes the
  `_holiday_here()` / `PLACE_ALIASES` guesswork. 09-11 was a holiday for 482
  people and a working day for 102; 11-11 for 36 (Assam and West Bengal).
- **`ApplyType` is nearly always empty** — 107 rows of 9,732. It records only
  what was applied for *through Pocket HRMS*, which is a small fraction of
  the leave actually taken, so it narrows the unexplained absences by a few
  percent and nowhere near empties them. **The "not proof of absence" line on
  the screen stays.**
- `-FD` / `-FH` / `-SH` are full day, first half, second half — proven by the
  punches (a `PL-FH` arrives 12:39, a `PL-SH` leaves 14:20), not read off the
  document. `PL`/`CL`/`SL`/`COFF`/`OD` are labelled; **`LD` and `AR` are NOT
  confirmed and deliberately render as the bare code** — a wrong label on
  somebody's leave record is worse than no label.
- **`CheckInLocation` is `2-2-2` on 4,669 rows.** A punch-device sentinel,
  not a place. `place()` drops it.
- `LeaveBalance` goes **negative** (112 rows, to -17.0). It is a running
  balance that can be overdrawn, so `None`, `0.0` and `-1.5` are three
  different things.
- `(EmployeeCode, AttendanceDate)` is unique across 9,732 rows, so it is a
  safe merge key. A live merge matched 2,079 of 2,079.
- A `Status` of `-` used to crash `status_tokens()` with an IndexError and
  take the whole fetch with it. `-` is this API's empty value everywhere.

**A failure of this second fetch is not a failure of the request.** The
punches are still worth having, `dayDetail: false` goes out on the response,
every row's `statusSource` is `derived`, and the screen says the statuses are
inferred. Losing the status is a degraded screen; losing the rows is no
screen.

The response also gained **`absentUnexplained`** — absent with no application
against it. It is computed once on the server so no screen re-derives it, and
it is what the reports and the Absent card count. `absent` alone still
includes approved leave, because that is the word HRMS uses.

### A blank row's meaning — HRMS states it, `_classify()` is the fallback

HRMS now says what each day was, per employee. `views._classify()` still runs,
but **only fills what HRMS did not answer** — `notYet`, `sunday`,
`optionalHoliday` — and stands in wholesale when the detail fetch failed.
Flags already set are never overwritten: where HRMS has spoken, it wins. The
four cases it can still work out on its own:

| flag | when |
|---|---|
| `notYet` | the date has not happened |
| `holiday` | a company holiday **at that person's location** |
| `weekOff` | a Sunday (Saturday is a working day here) |
| `absent` | a working day with nothing recorded — **the one that matters** |

**`absent` is still not proof of absence.** Leave is only visible where it
was applied for in Pocket HRMS, and most of it is not, so an unexplained
absence is unexplained — not unauthorised. Every screen showing it says so,
and that line must stay.

**Holidays are state-wise and must never be applied globally.** The 2026
calendar has 08-11 across most of India, **11-11 in Assam and West Bengal
only**, and 09/10-11 across the north. `_holiday_here()` matches the
calendar's location against the employee's, with `PLACE_ALIASES` bridging
the city/state gap (the directory says `ROORKEE`, the calendar says
`UTTARAKHAND` — and Roorkee alone is 88 people). A person with no location
gets only company-wide holidays, **except** head-office staff, who fall back
to `ATTENDANCE_HO_LOCATION` — 29 of the 83 HO-coded people have a blank
location and without that fallback they produced 30 false absences on every
Delhi holiday.

### `ATTENDANCE_HO_CODE_PREFIX` is a LIST

`HO,NA`. One prefix silently dropped `NA0001`–`NA0007`, who are in the HRMS
attendance feed and have **never** existed in the portal directory — so they
were invisible in the default view and missing from every count.

## Wishes (`accounts/wishes.py`) — the expiry rule is a WHERE clause

Colleagues can wish each other on a birthday or work anniversary from the
dashboard cards. The whole of the feature's "it disappears the next day" is
this: `Wish.occasion_date` holds the day the wish is FOR, and the recipient's
feed asks for rows dated today. A wish sent five days early is invisible until
the day; the morning after, the same query returns nothing.

**There is no cleanup job, and do not add one.** Nothing deletes a wish. The
feed empties itself when the date rolls over, which is the only kind of expiry
that cannot break by failing to run — a cron that stops would otherwise leave
last month's greetings on somebody's dashboard.

`occasion_date` is computed on the server from the recipient's own
`date_of_birth` / `date_of_joining` and **never read from the request**, or a
caller could file a wish against an arbitrary day and park it on a colleague's
dashboard permanently.

`next_occurrence()` is shared with `CelebrationsView`, and so is `today_ist()`.
That is deliberate: if the card said 15 March and this module filed the wish
for the 16th, every wish sent from that card would land on a day the recipient
is not celebrating, and nothing would reveal it until somebody's birthday.
Leave them shared.

Other rules the tests pin down (`accounts/test_wishes.py`):

* **Only people whose day is TODAY can be wished**, and that is a hard server
  check, not a frontend convenience: `occasion_date_for()` returns None unless
  the next occurrence of their date *is* today. The cards list the week ahead
  and "View all" the rest of the month, so most rows on screen are not
  wishable — the button is hidden on those (`is_today` on the payload) and
  this check is what makes hiding it more than a decoration. It was built with
  a 31-day window and wishes queued for the day; that was wrong, because a
  wish is something you send on the day, the way you would say it across the
  office. This is also not a general message channel; Messages is, and it
  keeps a thread.
* **Never anonymous.** `sender_name` is snapshotted beside the FK and always
  shown. A free-text box that reaches a colleague stays civil because it has
  your name on it.
* **One wish per sender, per person, per occasion, per year**, by unique
  constraint. Pressing the button again edits the message instead of adding a
  row.
* A first anniversary has not happened yet — same rule as the card.
* Marking seen clears the bell's dot and does **not** hide the wish. It is
  yours for the rest of your birthday.

**Deliberately not gated behind an `AppKey`.** Wishing a colleague is not a
tool somebody is granted; it belongs with the celebrations feed it hangs off,
which has always been open to every signed-in employee. This is the standing
"new tools go in AppKey + require_app" rule being consciously not applied, not
forgotten.

The celebrations payload gained `id`, `is_me` and `wished`. It still carries
**no employee code and no birth year** — it is the one piece of directory data
every employee sees about everybody, and `id` is a surrogate key, not a
company identifier.

Known gap: the 45 employees with no email address cannot sign in, so a wish
sent to one of them is recorded and never read. The button is still offered,
because they are on the card and the sender's intent is real.

## Company-wide mails (`accounts/broadcast.py`) — resumable, or not safe to run

The New Year greeting is the first of these: one personally addressed mail to
every active employee with an address, sent by `manage.py
send_new_year_wishes`. **There is no endpoint and no screen, deliberately** — a
mail to the whole company is not something anybody should be able to set off
from a browser.

- **It is resumable because it will be interrupted.** ~700 SMTP conversations
  each carrying a video attachment, over one Gmail account with a daily limit,
  is a job that stops part way. `BroadcastMailLog` is one row per person per
  campaign, unique on `(campaign, address)`, and the send skips anybody with an
  `ok` row — so running the command again reaches exactly the people the first
  run did not, and **nobody is mailed twice**. A failed row is retried; the way
  to force a retry by hand is to delete the row.
- **Why a table and not a counter:** which addresses bounced and why is the
  question somebody asks the morning after, and a count cannot answer it.
  Django admin lists it, read-only, for the same reason.
- **`read_attachment()` refuses an oversized video before the first mail.**
  Gmail rejects a message over 25 MB and base64 adds about 37%, so the file has
  to be under `MAX_ATTACHMENT_BYTES` (18 MB). Checked once, up front, because
  an oversized attachment is not a slow run — it is seven hundred identical
  failures. Over the limit the answer is `--video-url`, not a bigger cap.
- **SMTP is reopened every `RECONNECT_EVERY` (25) mails** and there is a
  one-second gap between sends. One connection carrying several hundred
  multi-megabyte messages gets dropped by the server, and a dropped connection
  fails every remaining recipient rather than one.
- **`salutation()` title-cases a shouted name and leaves a cased one alone.**
  HRMS stores most names in capitals, and "Dear PRAVEEN SHARMA" is not how
  anybody addresses a colleague — but `title()` damages "McLeod" and "K.V.
  Rao", so it is applied only where there is no lower-case letter at all.
- **`--only` is the proof-read path** and writes no log rows, so trying the
  letter on yourself neither skips you nor marks you done for the real run.
  `--dry-run` sends nothing at all.
- **The recipients are active HRMS employees and nothing else.** `PortalUser`
  is active-only at source (`EmpStatus: live`) and leavers are marked
  `is_active=False`, so `recipients()` needs no interpretation — but it is only
  as fresh as the last sync, so **run `sync_hrms` before a broadcast** or a
  recent joiner gets no greeting.
- The ~50 active employees HRMS holds no address for **cannot** be mailed and
  the command prints the count rather than letting the shortfall pass. The fix
  is an address in HRMS, not anything here.
- Sender is the HR letters account (`OFFER_LETTER_EMAIL_HOST_USER`), because
  this is a letter from People & Culture and should arrive from the address the
  company's other letters arrive from.
- **Most of the company is not on a company address** — roughly a quarter are
  `@apisindia.com` and the rest are the personal ones HRMS holds. `--domain
  official|personal|all` sends the two separately, because whether a company
  greeting belongs in somebody's private inbox is a P&C decision, not one this
  command makes for everybody. Two narrowed runs together still reach each
  person exactly once: resumability is per person, not per run.
- **`--skip` / `--skip-file` is the manual half.** Anybody being written to by
  hand is named, by employee code or address, and held back **without a log
  row** — a hand-sent mail must not be indistinguishable from an automated
  one. `--export <file.csv>` writes the list to work from, salutation already
  resolved. The directory carries accounts as well as people: the first QA dry
  run would have sent `A001` a letter beginning "Dear Admin".
- **`--extra-file` greets joiners HRMS has not caught up with** (52 of them in
  December 2026) from a `.xlsx`/`.csv` of Code / Name / Personal E Mail.
  `ExtraPerson` stands in for a `PortalUser` for the three fields a send
  touches, so those rows use the same send, log and resumability — no second
  code path. **They are never written into the directory**: that is HRMS's to
  fill, and rows invented from a spreadsheet would appear in every
  people-picker and headcount in the portal. The sheet is read *before* the
  first mail so a bad header stops the run; a row with no address is reported
  by line number and never guessed at.
- **A new greeting is a new `--campaign` key**, never a reinterpretation of an
  old one. `new-year-2027` is the first.
- **On QA, `--dry-run` or `--only` and nothing else.** QA shares the directory
  and the mail account, so a full run there mails the real company a second
  time. Same rule, and the same reason, as the FSSAI and PO reminder crons
  below: it is scheduled on the portal and nowhere else.

## Company Mailer - the screen, and why the send is on a thread

`accounts/broadcast_views.py` (`/api/broadcast/`), `broadcast_run.py` and
`features/mailer/` drive the same `accounts/broadcast.py` the management
command does. **There is no second implementation of a company-wide mail**,
which matters more here than usual: the failure mode of a duplicate code path
is seven hundred people getting the greeting twice.

- **`AppKey.COMPANY_MAILER` gates every endpoint, reads included.** It is the
  narrowest grant in the portal by intent - one press mails every employee
  from the company's address and cannot be taken back - and who has an
  address is a directory-wide fact an ungranted tile should not answer.
- **`people_for()` is the only place the recipient list is built**, so the
  count the screen prints above the button is the list the send works
  through. A screen that computes its own would eventually disagree with the
  send, and nobody would find out until afterwards.
- **The send runs on a thread and the request returns at once.** Hundreds of
  SMTP conversations can last hours; a browser cannot hold that and a blocked
  gunicorn worker is one not serving the portal. Progress is read back out of
  `BroadcastMailLog`, which the send writes per person anyway, so it is still
  right after a restart and right for a run started from the command line.
- **`BROADCAST_SEND_INLINE` runs it on the calling thread, for tests only.**
  A Django `TestCase` is one uncommitted transaction on one connection, so a
  second thread sees an empty database and writes rows the test cannot read -
  the send appears to do nothing at all. The tests run the real code inline
  rather than paying for `TransactionTestCase`; only `threading.Thread` goes
  unexercised.
- **`run_scheduled_broadcasts` WAITS for the send to finish, and that is not
  optional.** Cron exiting would kill the thread mid-run - it looked fine in
  testing and would have sent about four mails. One cron line every five
  minutes serves every future broadcast; the time is picked in the browser,
  because editing `/etc/cron.d` from a web request is not something this
  portal is going to do.
- **A test send takes its address from the session and writes no log row.**
  It cannot be aimed at anybody else, and proof-reading the letter five times
  does not mark the sender done for the real run.
- **Uploads are kept in `broadcast_files/`, not under `media/`.** Everything
  there is served by URL on our own origin, and this holds a spreadsheet of
  colleagues\' personal addresses. Same reasoning as `pms/erp_download.py`.
- Migration `0025_broadcast_campaign` was **hand-stripped of six `AlterField`
  operations on `id`** that the generator swept in. That drift predates this
  work and rewriting the primary key of `PortalUser` and `ActivityLog` on a
  live MySQL install is not something to bundle into a mail tool.

## Birthday & anniversary mail (`accounts/celebration_mail.py`) — 1 Jan is not a birthday

A mail from People & Culture that arrives on the day by itself, so nobody is
missed on a Sunday or on a plant floor. `manage.py send_celebration_wishes`,
from cron. The in-portal wishes (`accounts/wishes.py`) are the other half and
are unchanged — colleagues still wish each other on the dashboard.

**The single most important fact here, and it is measured.** 35 of 622 active
people carry a date of birth of **1 January** — 5.6% of the company on one day,
against a 2.1 daily average and a second-placed real date (15 July) of 9. That
is **16.3× the average day**, which no real population does, and their birth
*years* spread normally across 1974–2004. It is the standard Indian HR stand-in
for "date not known": the year came off an ID document or a stated age and the
day/month were filled in as 01-01.

So `PLACEHOLDER_BIRTHDAYS` holds `(1, 1)`, those birthdays are **held back and
named**, and the command prints them with the fix (a real date in HRMS).
Without it, 1 January would wish 35 people a happy birthday on a day that is
not theirs, every year, from the company's own address. `--include-placeholder`
is the escape hatch for once somebody confirms a date, and is never the default.

**It applies to birthdays only.** A joining date on the 1st is not suspect —
the same directory joins 25 people on 1 April, 24 on 1 October and 22 on
1 July, because companies genuinely onboard in batches. Those anniversaries are
real and are mailed. Applying the guard to both would silence every batch
intake.

The rest:

- **Whose day it is, is computed in one place.** `wishes.next_occurrence` and
  `wishes.occasion_date_for` decide it here too, and a test asserts the card
  and the mail agree day by day. A second copy would let the card say 15 March
  while the mail went on the 16th, invisible until somebody's birthday. It
  inherits the leap-day fallback (29 Feb → the 28th) and "a first anniversary
  has not happened yet" for free.
- **The day is the campaign key**, so `BroadcastMailLog`'s unique
  `(campaign, address)` makes the send idempotent *per day*:
  `birthday-2027-03-15` can reach one person once. That is what makes the cron
  safe to run hourly, safe to re-run after a failure, and safe for somebody
  checking by hand — and next year is a new key rather than a second reading of
  this one. The table is reused rather than copied, for the same reason there
  is one send engine.
- **A birthday mail never mentions age, and a test pins it** — no digit appears
  in the subject or the text at all. The celebrations payload deliberately
  carries no birth year; a mail printing an age is worse, because it is in
  writing and from the company. Only the anniversary counts years, because
  years of service is the point of an anniversary and is not private.
- **The mail body IS the poster** — a dark card with a glow, the person's name
  in large type, teal for a birthday and amber for an anniversary. Chosen over
  a rendered image on purpose: an image needs a font on the server, is blocked
  by default in several clients, is unreadable to a screen reader, and is drawn
  at one fixed width. Tables and inline styles, gradients written as a
  `background-color` then a `background-image` so Outlook renders the solid
  underneath rather than nothing.
- **The two copies of the letter say the same thing**, and a test checks it:
  the text part is a real letter, not a note saying to turn HTML on.
- `--preview <address>` sends both samples to one address and **writes no log
  row**, so proof-reading cannot mark a real recipient done. It uses a made-up
  name rather than a colleague's.
- People HRMS holds no address for are **named**, not counted — they are still
  on the dashboard card, so colleagues can wish them on screen, but no mail can
  reach them. A held-back placeholder is not also listed there: one record under
  two headings asks somebody to fix an address so a mail can go out on a day
  that is not their birthday.
- One person can have both occasions on one day and then gets two mails —
  about two people a year across the directory. Honest, and it needs no third
  design nobody ever sees.
- **The cron is PORTAL-ONLY**, same rule and same reason as the FSSAI and PO
  reminders: QA shares the directory and the mail account, so a real run there
  mails the actual company a second time. **On QA, `--dry-run` or `--preview`
  and nothing else.** Remember the host clock is `Etc/UTC` — subtract 5h30m
  from the IST time meant.
- The directory carries accounts as well as people (`A001`, named "Admin").
  That one is caught by the placeholder guard today; a non-person with a
  real-looking date of birth would not be, so it is worth a look if one ever
  appears in the dry run.

## Never ask the database what day it is — MySQL here has no timezone tables

`CONVERT_TZ` returns **NULL** on both MySQL installs. Verified on the live
portal: `connection.mysql_server_data['has_zoneinfo_database']` is `False`,
because `mysql_tzinfo_to_sql` was never run. NULL is not an error — it
matches no filter, raises nothing, and logs nothing.

So these two compile to a query that silently counts zero, forever:

```python
qs.annotate(day=TruncDate('created_at', tzinfo=IST))   # NO
qs.filter(created_at__date=today)                      # NO
```

Both read correctly on a developer's SQLite and return 0 on every server.
The Sign-ins page shipped this way and told the company nobody had signed
in for a month while 233 sessions sat in the table; the Help Desk overview
reported 0 tickets raised today, every day. Neither looked broken, which is
what makes this worth a section.

Use a datetime range against an IST midnight boundary instead:

```python
from config.tz import ist_day_start
qs.filter(created_at__gte=ist_day_start(day),
          created_at__lt=ist_day_start(day + timedelta(days=1)))
```

A plain datetime comparison means the same thing on SQLite and MySQL, with
or without the zone tables. Where a query needs grouping by day, pull the
window once and bucket it in Python with `timezone.localtime(x, IST).date()`.

**Loading the zone tables is not the fix.** It needs DB root, has to be done
on all three installs and again on any new one, and leaves the trap armed
for whoever writes the next date query. The test to write is that the
generated SQL converts no zones at all — SQLite has no such gap, so that
invariant is the only part of this testable from a developer machine. See
`AdminLoginStatsTests.test_it_never_asks_the_DATABASE_to_convert_time_zones`.

## Plant Manpower (`manpower/`) — the register adds up two different ways

The plants keep a daily manpower register by hand, one row per person per
day. It stays the input: somebody uploads a day, a week or a month and the
rows are kept as a batch, the way the CTC Calculator keeps candidates.
Gated on `AppKey.MANPOWER` (`'manpower'`), because a register carries every
worker's hours and who came in on their weekly off.

**Two totalling rules, and both are right:**

```
working day    Total = shift hours (8.5) + extra hours
weekly off     Total = extra hours alone
```

On a weekly off the person is not on shift at all, so every hour worked is
extra and there is no 8.5 to add. Verified against the real 01-11-2026
register: all 12 rows satisfy one rule or the other exactly.

**The weekly off is per person, not per date, and the remark is the only
authority.** `sheet.is_week_off()` reads the Remark column and nothing
else. 01-11-2026 is itself a Sunday, and on that one day Quality wrote
"Sunday" against its rows and totalled extra-only, while Maintenance left
the remark blank and totalled 8.5 + extra. A first cut fell back to "a
Sunday with a blank remark is the weekly off" and flagged eight correctly
filled Maintenance rows as wrong. A continuous plant rosters its off days
across the week, so the calendar cannot answer this and must not try.

Where a blank-remark row is nonetheless totalled as an off day, `check()`
says exactly that and asks for the remark — it never re-decides the
arithmetic. That distinction is load-bearing: a row totalled by the *other*
rule is a paperwork problem, a row matching *neither* is an arithmetic one,
and reporting both the same way produced a "needs a look" list mostly full
of rows that were filled in correctly.

**Nothing is rejected for disagreeing with itself.** The register is a
record of what the plant filed, and a row that does not add up is the most
useful thing on the dashboard. **Only a row with no readable date or no
name stops the upload**, because it cannot be placed — and then nothing at
all is stored, so a half-loaded register never has to be untangled.

That rule shipped with a hole in it and a real register found it within the
hour: a non-numeric hours cell was raised as a *file* problem, so one cell
reading `10..5` refused all 2,699 rows. An hours typo is a problem with the
row, and that row is precisely what somebody needs to see. It now loads,
counts no hours, and says why. **The figure is never recovered** — `10..5`
is 10.5 or 10.05 and nothing here can tell which, and a guessed hour lands
in somebody's overtime.

Where a figure could not be read, `check(readable=False)` skips the
arithmetic entirely. "Total 0 follows neither rule" on top of the typo is a
second sentence about the same mistake.

Six spellings of a shift time appear in one day of one plant and all six
are read (`SHIFT_RE`): colon or full stop, any case for am/pm, "TO"/"To"/
"to", and the space before the second time optional. Anything outside those
shapes is left unparsed and reported — **never guessed**, because a guessed
shift produces an on-site span nobody can check. A shift ending earlier
than it started runs into the next day.

A person is identified by employee number **where they have one, and by
name where they do not**. Four code formats appear (`RK00039`, `C002527`,
`NP000022`, a bare `7`) and some rows carry none, so counting by code alone
merges every code-less row into one phantom worker, and counting rows
counts a fortnight of one man as fourteen people.

`summary.py` computes every figure the screen draws, for the same reason
attendance does: a number on a card, the same number in a chart and the
same number in an export cannot be allowed to disagree.

**Day or night is decided once at parse time and stored** (`ManpowerRow.
is_night`), never worked out in a query. Two reasons: the project rule is
never to ask the database what time it is, and a SQL hour expression would
file every row whose shift text could not be read as a day shift. Such a
row is neither, and the Shifts screen says how many there are.

**A weekly off with no hours on it is a rest day taken, not a finding and
not overtime.** `check()` reports "no hours recorded" only on a *working*
day, and `summary._came_in_on_an_off_day()` is what every "weekly offs
worked" figure counts — marked as an off day **and** with hours against
it. Counting the marking alone turned every rest day in a continuous plant
into an overtime figure, on the one tile a plant head reads first.
`headline.restDays` reports the other kind beside it; the two are never
added together. The `daytype` filter offers both by name (`off` is every
marked row, `offworked` only the ones somebody came in for).

`avgHoursPerDay` divides by the rows that **have** hours, never by every
row — dividing by days nobody worked reports a shift length nobody works.

**`summary._issues()` counts rows, not sentences.** One row can carry three
unreadable figures (shift, extra and total all mistyped) and counting the
sentences reported three rows where the register has one.

**Shift spellings that could not be read are printed back**
(`summary._unread_shifts()`, commonest first, capped at 20). Without it the
Shifts screen can say three thousand rows were unreadable and nothing can
say which spelling did it — on the first real month, three quarters of the
rows were unparsed and the page was a dead end. `CLOCK_RE` now also reads a
24-hour "20:00 to 08:00", but **only where one hour is 13 or more**: "8:00
to 5:00" is a shift somebody left the am/pm off and either reading invents
a shift nobody typed.

The dashboard's `filters` block says what the loaded registers actually
contain — the departments and designations present, the `span` of dates
they cover, and which day/night and working/off choices exist at all — so
the page can refuse to offer a filter whose only answer is nothing. It is
measured over **every visible row**, never over the filtered ones: a
dropdown that shrank as you used it would take away the option you needed
to get back.

Re-uploading the same day does **not** replace it. Both uploads are kept
and both are counted; the page lists them separately. Quietly replacing a
day would lose the one somebody is about to ask about.
## FSSAI licence reminders (`pms/fssai.py`) — the daily mail needs cron

Letters Generator › FSSAI License Reminder. The ERP customer sheet is uploaded
and **replaces** `FssaiCustomer` whole; each mail lists customers whose end
date is before today (EXPIRED) or within `WARN_DAYS` = 2 (today included).
Dates in the sheet are **day-first** (`04-09-26` is 4 September 2026); a row
whose end date cannot be read is reported back, never guessed.

- Each recipient gets their **own** mail ("Dear <name>"), so nobody sees the
  others. At most `MAX_RECIPIENTS` (5), saved on `FssaiReminderConfig`.
- Every endpoint needs the Letters Generator grant (`AppKey.OFFER_LETTERS`),
  not just a session — the recipients setting decides where a customer list
  is mailed. Settings changes and sends are written to `ActivityLog`.
- "Test to me" sends only to the caller's own directory address.
- **The daily send is `manage.py send_fssai_reminders`, run from cron**
  (`0 4 * * *` UTC = 09:30 IST). Nothing sends on its own without that entry. It does nothing
  unless the page's "Send automatically" is on, sends at most once per day
  (`--force` overrides), and stays silent when nobody is due.
- **The sender is `FSSAI_EMAIL_HOST_USER` / `FSSAI_EMAIL_HOST_PASSWORD`,
  falling back to the HR letters account (`OFFER_LETTER_EMAIL_HOST_*`) where
  they are unset** — which is what it did before and what it still does on a
  server that has not been given the pair. It has its own setting because
  unlike the other letters this one leaves the company, to customers' own
  contacts, on a schedule with nobody watching: the account it goes out from
  should be choosable without moving the offer letters with it. The password
  is the account's **Google App Password**, not its sign-in password, and it
  lives in `.env` on each server only.
- The mail is signed "Regards, Automation Team, APIS India Limited" — no
  person's name, since it goes out on a schedule. `signed_by` is kept on the
  config but no longer printed, and the page no longer asks for it.
- `cc` (up to `MAX_CC`, 10) is put on the **first** recipient's mail only, so a
  CC'd person gets one copy rather than one per recipient. A test send never
  carries it, and an address already in the recipients is dropped from it.

## The punch popup (`attendance/punch_today.py`) — now everyone, one switch

`GET /api/attendance/my-punch/` answers the caller's **own** punch for today
and when their 8 h 30 min ends. The employee code comes from the session, never
from the request, and the upstream API key never reaches the browser or a log.

**It is off unless the server asks for it, and that switch outlived the
pilot.** `PUNCH_POPUP_ENABLED` defaults to off, so a server that says nothing
serves nobody — deliberately that way round, because this decides whether a
popup lands in front of everyone who signs in and no deploy should opt a
server in. **It is a per-server `.env` line, so opening the popup to everyone
in code does nothing on a server that has not set it.** QA carries
`PUNCH_POPUP_ENABLED=1`. The live portal needs the same line adding before
anybody there sees the popup at all.

**The department pilot is over.** It ran for Information Technology and
People & Culture, was tested, and was opened to **every employee** on
29-12-2026. `PUNCH_DEPARTMENTS` is now an **empty frozenset, which the gate
reads as "everybody"** — `may_see_punch` returns True for any department,
including a blank one (29 head-office records have no department filled in and
they are served too).

**Empty rather than deleted, and that is the point.** The pilot's spellings
move to `PILOT_DEPARTMENTS`, which is still in the file and still tested.
Narrowing the popup again — to one plant, to one shift — is then copying one
name into `PUNCH_DEPARTMENTS`, not rewriting and re-testing a gate under
whatever pressure made the narrowing necessary. A test pins that the gate
still *works* when a set is put back, because a mechanism nothing exercises
rots silently and the day somebody needs it they discover it never did.

The spellings were the expensive part, which is why they are kept rather than
thrown away. `PortalUser.department` holds whatever HRMS's own Department
column says, which is **not** the canonical list in `pms/welcome_aboard.py`
that People & Culture maintain for forms. `_dept_key()` lowercases, turns `&`
into "and" and drops punctuation, so `IT`, `I.T.`, `Information Technology
(IT)`, `HR`, `Human Resources` and `P&C` all land on one key. It is an
**exact match on that key, never a substring** — a substring rule let "Admin &
Facilities" in as "Admin" and "IT Hardware Sales" in as "IT", and the test
still proves those near-misses stay out of the set. `HR` / `Human Resources`
are in it because the department was renamed to People & Culture and the HRMS
column was not necessarily renamed with it.

**Still exactly one copy, and still not in TypeScript.** The browser cannot be
the authority on who a feature is for. The two frontend pieces render nothing
for a `403 {"allowed": false}` and that is the whole of their knowledge.

A refused caller learns nothing about the attendance system — not even whether
it is configured.

**The shift starts at 09:30, not at the punch-in.** `SHIFT_START`: a punch-in
before 09:30 does not start the 8 h 30 min early — it still runs 09:30–18:00 —
and the minutes before 09:30 are extra time, returned as `earlyMinutes` beside
`shiftStart` / `shiftEnd`. A later punch-in starts the shift at the punch-in.
The frontend's `shiftWindow()` applies the same rule; keep the two in step.

## PO receipt reminders (`pms/po_reminder.py`) — FSSAI's twin, also needs cron

Letters Generator › PO Receipt Reminder. Same shape as the FSSAI reminder above
(upload replaces `PoReceiptLine` whole, ≤5 recipients each with their own mail,
CC on the first mail only and never on a test, `AppKey.OFFER_LETTERS` gate,
`ActivityLog` on settings and sends, same sender account via `fssai._connection`).

- Reads only Vendor Name, Purchase Status, No., Description, Order Date and
  Expected Receipt Date from the ERP purchase-line export. Header match is
  exact, so "Buy-from Vendor No." / "Document No." are never read as "No.".
- **Rows hidden in the sheet (an Excel filter, or hidden by hand) are skipped**
  and counted as `uploaded.hidden`. People filter the export and upload it
  expecting only what they see; a filter hides rows without deleting them, so
  reading every row put filtered-away vendors on the page. This is why
  `read_sheet` does not open the workbook `read_only` — a read-only sheet
  cannot say which rows are hidden.
- The mail is **two tables in the body, no attachment**: DUE IN NEXT
  `DUE_DAYS` (7) DAYS first — expected today..today+7, its last column is the
  expected date under the name "Due in next 7 days" — then OVERDUE, expected
  1..`MAX_OVERDUE_DAYS` (**30**) days ago with a Days Overdue column. Anything
  more overdue than that is left out of the mail entirely, by request.
- `po/download/` returns the same two lists as an .xlsx for the page's
  "Download Excel" button only; it is never mailed.
- **Daily send: `manage.py send_po_reminders` from cron.** Same rules as
  FSSAI's: only when switched on, once a day (`--force`), silent when nothing
  is due. Migration `pms/0026_po_reminders`. Installed 2026-12-22 as
  `40 9 * * * root` in `/etc/cron.d/apis-scheduled`, i.e. 15:10 IST — see the
  note below, which applies to both reminders and is the thing to read before
  touching either.

## Both reminder crons are PORTAL-ONLY, and the host clock is UTC

Two facts about `send_fssai_reminders` and `send_po_reminders` that are not
visible from the code and have each already caused a wrong instruction.

**They are scheduled on the portal and nowhere else.** Both mails leave the
company — FSSAI to customers' own contacts, PO to vendors — so the same line on
QA does not test anything, it sends the same people a second mail every day.
QA is not inert either: on 2026-12-22 a QA `--dry-run` printed `Would mail
roshan@apisindia.com: 114 expired, 0 expiring`, meaning "Send automatically" is
on there with a real recipient and only the absence of a cron entry is holding
it. **Test on QA with `--dry-run` only.** The live entries are:

```
0 4 * * * root  cd /var/www/html/apis-portal/backend && ./venv/bin/python manage.py send_fssai_reminders --from-erp >> /var/log/apis-fssai.log 2>&1
40 9 * * * root  cd /var/www/html/apis-portal/backend && ./venv/bin/python manage.py send_po_reminders   >> /var/log/apis-po.log    2>&1
```

**The server's own clock is `Etc/UTC`, so the numbers are UTC, not IST.**
Django is `Asia/Kolkata`, so `timezone.localdate()` inside the commands is
right and the mail covers the correct day — it is only the *firing time* that
is shifted. Every entry in that file was originally written as though the
numbers were IST and they are not. The FSSAI line was corrected on 2026-12-23
on Anshul's instruction: `30 9` (which was going out 15:00 IST) became `0 4`,
so the customer mail now leaves at **09:30 IST** as its docstring always
claimed. **The PO line is still `40 9`, i.e. 15:10 IST** — not moved, because
it mails vendors and is a separate decision. **Any new entry in that file is in
UTC — subtract 5h30m from the IST time you mean.**

## ERP customer list download (`pms/erp_download.py`) - Selenium, not an API

`manage.py download_erp_customers` signs in to the ERP (Business Central web
client, username + password form) with `ERP_USERNAME` / `ERP_PASSWORD` from
`.env`, types "customer list" into the ERP search bar, opens **Customer List**
from "Go to Pages and Tasks" (page 50042, the ERP's own customer page -- NOT the
standard Customers page 22, which has no FSSAI, City or group columns), and
clicks Share -> Open in Excel. The list opens as a popup, so the popup's own
Share button is tried first. `ERP_SEARCH_TEXT` / `ERP_SEARCH_RESULT` override
the two names. The file lands in `erp_downloads/` (beside
`manage.py`, gitignored) as `customers_<timestamp>.xlsx`. **Never under
`media/`** -- everything there is served by URL, and the sheet carries every
customer's phone, GST and PAN. `--show` runs the browser visibly, `--import`
then loads it into the FSSAI reminder exactly as the page's upload does
(replaces `FssaiCustomer` whole; an unreadable file replaces nothing).

- There is no API key for the ERP, so this drives Google Chrome. **The server
  running it needs Chrome installed**; Selenium Manager fetches the driver.
- Business Central draws pages inside iframes, after load. `_find()` searches
  every frame and waits; do not replace it with a plain `find_element`.
- "Open in Excel" exports the columns of the signed-in user's own view. On
  22-12-2026 it gave 3,585 customers, 38 columns, 622 with an FSSAI end date.
- **`--import` refuses a download that is less than half the size of the last
  one** (`SHRINK_LIMIT`), because a part-finished export is otherwise silent:
  it replaces the whole list, dates itself today, says "ERP auto-download", and
  the only sign is a much shorter mail. `--allow-shrink` overrides it, and the
  first ever import has nothing to compare against. When `--from-erp` hits this
  the mail still goes from the list already loaded.
- A link rebuilt with `urlencode` turns "APIS - Live" into `APIS+-+Live`, and
  BC reports that company as nonexistent. Navigation goes through the search
  bar, so no URL is built at all.
- **The whole FSSAI day can be one cron line:** `send_fssai_reminders
  --from-erp` downloads and loads the list, then mails, under the same rules
  as before (switched on, recipients set, once a day). The ERP is only signed
  in to when a mail is actually going out. If the ERP fails, the mail still
  goes from the last list loaded and the failure goes to stderr. **The
  portal-only rule above applies unchanged**: this is the portal's existing
  FSSAI line with `--from-erp` added (and Chrome installed there), never a new
  line on QA. Add the flag to that line rather than adding a second one: the
  plain one, run first, would send before the refresh. On QA, test with
  `download_erp_customers` (no mail) or `--from-erp --dry-run`.
- Files in `erp_downloads/` older than `KEEP_DAYS` (30) are pruned on each run.
- The password is typed into the sign-in box and nowhere else. A failure
  after sign-in saves a screenshot beside the download; none is taken on the
  sign-in page.
- Chrome downloads into a temp folder and only the .xlsx is moved out: Chrome
  drops its own on-device AI model (33 MB, as `downloads.htm`) into whatever
  download folder it is given.

## NPD Master Tracker (`npd/`) - the HOD runs it, the assigned person updates

- **NPD HOD** (`NpdManager`, named by a super admin from the page's "NPD HOD"
  button) adds products, chooses who may update each one ("Give access to",
  `owner`), changes that later, and removes finished products. `can_manage()`
  is the one check -- super admin or an HOD who still has the NPD grant.
- **The NPD HOD can view and edit every product**, whoever it is assigned to
  (same as a super admin). An HOD's own updates still mail nobody.
- **"NPD Tracker - full access"** (`AppKey.NPD_FULL`, ticked in the Admin
  Console) makes `can_manage()` true: everything the HOD does except Reset
  (`is_hod` only), and they are not an HOD, so their writes still mail the
  HODs. It **implies `NPD_TRACKER`** through `accounts.models.IMPLIED_APPS`,
  applied in `PortalUser.allowed_apps` (which `can_open()` now reads), so the
  sign-in's list, the sidebar and every `require_app` agree on one tick.
- **The HOD is mailed when the assigned person writes anything** on a product
  (update, stage details, brief) -- `npd/notify.py`, one mail per HOD, called
  after the save, never raises. **An HOD's own update mails nobody.** Sender
  is **apisfunclub@gmail.com only** (`NPD_EMAIL_HOST_USER`, default that
  address; `NPD_EMAIL_HOST_PASSWORD` its App Password). No fallback sender:
  without the password nothing is sent.
- Brand and Category are dropdowns from `BRANDS` / `CATEGORIES` in
  `npd/models.py`; the frontend reads them from the list endpoint.
- **Drop / Hold** (`NpdHaltView`, `products/<id>/halt/`, HOD or super admin):
  stops a product that is not yet done -- `halt` = `hold` (paused) or
  `dropped`, with an optional reason. A stopped product takes no updates
  (`canUpdate` is false, every write view refuses), leaves the Tracker tab for
  "Hold / Dropped" and is not counted as in progress. Nothing is deleted;
  `halt: ""` resumes / restores it where it stopped.
- Brief details show the latest three (newest first) in View details only (not
  on the main page), with a "more" button for older ones; the Excel carries
  all of them in the Products sheet. The Artwork proofs sheet's Remarks column
  lists every accept / reject entered against that proof, with its details.
- **The Update form writes `kind='progress'`** (`stages/<n>/` with
  `"progress": true`): a stage from the dropdown, details, optional "complete",
  no activity. These show **only in View details** ("Updates", latest three +
  more) and in the Excel's "Updates" column; the stage popups leave them out.
  The stage popup's own Add form still writes `kind='stage'` and must name an
  activity.
- **View / edit rights** (`NpdAccess`, `products/<id>/access/`, HOD or super
  admin). A product is listed only to the HOD, super admins, its owner and
  people with a rights row -- everyone else with the NPD grant sees nothing of
  it. `edit_stages(user)` is the one write check: owner / HOD / super admin / Edit
  with no stages = every stage; Edit with stages = those only. Brief details
  need every stage (`can_update`). The response's `editStages` drives the UI;
  `access` (the list) goes to managers only. Anyone who is not an HOD writing
  -- owner or rights holder -- mails the HODs, same as before.
- **The Rights picker lists every employee from the punch-in API**
  (`npd/employees.py`, `GET /api/npd/employees/`): the same `API_URL` /
  `API_KEY` source as `attendance/punch_today.py`, asked for today with no
  employee code, which returns one row per employee. Cached 6 h; falls back to
  the directory if the API fails. A pick is matched to an intranet account by
  employee code -- no account (or no email) means it cannot be picked --
  and giving rights grants NPD Master Tracker automatically (logged).
- **Reset** (`POST /api/npd/reset/`, `{"confirm": "RESET"}`) deletes every
  product with its updates and rights. **NPD HOD only** (`is_hod`) -- not
  super admins -- and the button shows only when the list says `canReset`.
  The HOD list is kept; the counts go to the activity log.
- **Stage attachments** (`NpdAttachment`, migration `npd/0015`): files at
  Recipe, CLT, Lab Test, Packaging, Artwork and Costing only
  (`ATTACH_STAGES`). `.jpg/.png/.pdf/.pptx`, checked by extension **and**
  opening bytes, 25 MB max. Upload `POST products/<id>/stages/<n>/files/`
  needs edit rights at that stage; `GET products/<id>/files/<fid>/` streams
  it to anyone who can see the product; DELETE is the uploader or a manager.
  Stored under `media/npd/`, which `config/urls.py` refuses to serve. Removing
  a product or Reset deletes the files too (post_delete signal). No HOD mail.
  A file can belong to an update (`update`, `npd/0017`; upload with
  `updateId`, which must be an update at that stage): the stage popup's Add
  form sends its files that way and each update card shows them on the right.
- **Stage 5 is CLT and stage 6 is Lab Test** (was Lab Trial, before CLT).
  The database stores stage indexes only, so `npd/0016` swaps 4 and 5 in
  updates, completed stages, rights and attachments. Any future reorder of
  `PHASES` needs the same kind of migration, and the frontend's `PHASES` too.
- The HOD mail is **HTML with a plain-text copy** (`notify.build()`): the
  stage name sits on the highlighted box with the note, then a details table.
  `GET /api/npd/mail-preview/[?id=<update>][&format=text]` renders it, **only
  where DEBUG is on** (404 on QA/Live, as it needs no sign-in).

## Manpower Planning (`manpowerplan/`) — a signed budget, and requests past it

A different tool from Plant Manpower (`manpower/`), which is the plants' daily
*register* of hours worked. This one holds the **sanctioned headcount** and the
requests to exceed it. Gated on `AppKey.MANPOWER_PLAN` (`'manpower-plan'`).

**The sanctioned number is never edited by an approval.** A department's
effective headcount is `BudgetLine.sanctioned` plus every approved
`Requisition` covering the day asked about, computed in `effective_for()` and
never written back. Writing it back would destroy the thing the budget is for
— the signed figure still has to read 367 in March whatever happened in
between — and would make a request impossible to withdraw or let expire.

**The 2026-27 sheet is seeded in migration `0002` and reconciles six ways.**
20 rows: on-roll staff 50, on-roll workers 33, contract workers 271, contract
staff 6, upcoming 7, **total 367**. `seed.check_budget()` asserts all six plus
every row's own columns, the migration refuses to seed if any of it fails, and
a test proves `check_budget` catches a planted typo. Transcribing twenty rows
by hand is the realistic failure here and no reviewer would catch it by eye.

Two things on the paper are deliberately kept rather than tidied:

- **Two rows carry a handwritten amendment that contradicts the print** (QC
  and Boiler, both On-roll W). The **printed** figure is used, because that is
  what the column totals add up to and what the HOD signed under; each row's
  `note` says so and the screen prints it.
- **HRMS lists BLOW MOULDING MACHINE twice** (`BBM`, `PBM`) and has **no
  Operation department** though the budget has an Operation row. Both are
  kept as they are — `OPS` is marked `in_hrms=False` and the screen says "not
  in HRMS". Merging or inventing would hide a gap only HRMS can close.

**The ladder is RM → HOD → Plant Head → HR** (`Requisition.LADDER`, the only
place the order is written). All four `RequisitionStep` rows are created when
the request is raised, so the whole ladder is visible from the first moment.

- **A rung the raiser holds is `SKIPPED`, never `APPROVED`.** They did not
  approve anything; they are simply not asked to approve their own request,
  and the trail has to be able to say which of the two happened.
- **A rung with nobody named blocks the request, and the form refuses to
  raise one.** Better a refusal at the point of asking than a request parked
  forever on an empty role, looking live. Removing the last holder of a rung
  that has requests waiting on it is refused for the same reason.
- **`may_act()` excludes super admins.** Approving headcount is a
  line-management act and the intranet's administrator is not in that line.
  They can see everything (so somebody can answer "where is this stuck") and
  approve nothing.
- Naming somebody as an approver **grants them the tool** (logged). An
  approver who cannot open it can never approve.

**The actual column is read, never stored, and says when it is incomplete**
(`roster.py`). It comes from the punch feed, the same source as the punch
popup. Three rules:

- **A department the feed spells differently is counted as `unmatched`, never
  guessed into the nearest one.** The list goes back with every answer and the
  page prints it — a department quietly missing forty contract workers reads
  exactly like one that is under strength.
- **`key()` drops the connector rather than normalising it**: "Filling &
  Packaging" and "Filling and Packaging" must produce the same key, and a
  full stop is deleted rather than spaced so `I.T.` matches `IT`. Getting the
  first wrong loses the 100-person Filling department.
- **The directory fallback is marked `partial`.** Most of the 271 contract
  workers have no intranet account, so a directory-sourced actual is not a
  smaller number, it is a different question — the page says so.

### Two questions, never one: the grant, then the rights (`manpowerplan/rights.py`)

`AppKey.MANPOWER_PLAN` answers whether somebody may **open** the tool.
`rights.rights_for(user)` answers what they may **do** inside it and **for which
departments**. Every view asks both, in that order, through one helper
(`views.Scoped.open(request, right)`) — so a new endpoint cannot be written that
checks the grant and forgets the right; the two arrive in the same line or not
at all.

**A missing row fails closed.** Somebody with the tool and no `Access` row is a
VIEWER over their own department — they read the plan and nothing else. Not "no
access" (a person who was granted the tool is meant to use it) and emphatically
not "whatever the last admin assumed". That closed default is what makes
forgetting a row harmless, and it is what every person looks like on the day the
tool is granted. **Deploying this does not widen anybody**, which is also why
nobody can raise a request until somebody is made a Supervisor.

The nine rights are named once in `rights.py` and the strings go to the browser,
which draws screens from them: `view_plan`, `raise_request`, `view_people`,
`view_attendance`, `view_analytics`, `manage_budget`, `manage_ladder`,
`manage_access`, `export`. Six presets (`Access.LEVELS`) map onto them;
`Access.overrides` is a per-person exception dict.

- **Only the level is stored, not a flat list of rights.** Changing what
  "Manager" means then reaches everybody who is one, instead of leaving a
  hundred stale copies behind.
- **An override can never grant `manage_access` or `manage_ladder`.**
  `rights_for` strips both from anybody below ADMIN whatever the dict says — a
  stale override must not be a second way to mint an administrator.
- **Being named on the ladder is a floor, not a level.** Anybody with a
  `DeptRole` row gets the Supervisor rights unioned in and their departments
  added to scope; a plant-wide rung (Plant Head, HR) makes the scope the whole
  plant. A request is about to land on their desk and an approver who cannot
  open the plan cannot judge it. It only ever adds.
- **A super admin gets every right and still cannot approve.** `may_act()`
  excludes them on purpose. Both halves are needed: an administrator who cannot
  see is useless, one who can sign for a plant head is a hole in the chain.
- `scope=OWN` is matched from the text on the person's own HRMS record by the
  same `key()` the headcount uses. **No match is no department** — never the
  whole plant and never the first row in the list.

**The scope narrows the queryset, not the screen.** `Rights.filter(qs)` is
applied in the view; rows a person may not see never reach the browser. The
**summary figures are computed over exactly the rows going back**, so a
supervisor cannot read a plant-wide total off a scoped list — and the CSV
export goes through the same `Rights.filter`, because a download button is the
commonest way round a permission layer.

### The workforce board (`manpowerplan/workforce.py`)

One row per employee with today's punch, from the same feed as `roster.py` but
cached shorter (a headcount changes when somebody joins; a punch changes all
morning). **Two rights, not one:** `view_people` gets the roster,
`view_attendance` adds the punch times — and where it is missing the time
fields are **absent from the payload**, not blanked, because `?? ''` in a
browser turns "you may not see this" into "they did not swipe", which is an
accusation about a named colleague.

- **Nothing is guessed from a time.** The feed either carries a shift column or
  it does not; where it does not the shift reads "not in the feed". Lateness is
  measured against the 09:30 general-shift start, so it is reported only for
  people the feed says are on general shift — or for everybody when there is no
  shift column, and then it is marked `lateAssumed` and the screen says so. A
  21:50 punch on C shift is never called late.
- Unmatched departments are kept with `departmentId: None` and counted, exactly
  as in `roster.py`.
- The directory fallback has no times at all, so `present` is `None` rather
  than `False` and the whole answer is marked `partial`. Everybody reading as
  absent would be the worse failure.

### The ladder tells people now (`manpowerplan/notify.py`)

The first version measured the problem and did not touch it: a request reached
a rung, the holder of that rung learned nothing, and the Analytics screen grew
a "sitting the longest" card about it. One short plain-text mail now goes out
on every move, to the side the move is news for — the rung it landed on, the
raiser when somebody signs, the people who were holding it when it is
withdrawn, the raiser again when HR records a joiner.

Same plumbing as `roompulse/notify.py` on purpose, and the same two rules:

- **Called after the save and the `log_activity`, never before.** A mail about
  a step that then failed to commit is worse than no mail.
- **`_safe` wraps every entry point and SMTP sends on a thread.** Approving
  headcount and telling somebody about it are two different jobs, and SMTP is
  the one allowed to be unavailable. A plant head clearing eight requests does
  not wait sixteen seconds for Gmail.
- **Nobody is mailed about their own action.** Every function filters the
  actor out of its own recipient list, so an HOD who also holds the RM rung
  does not mail himself on the way past.
- The mail carries the **justification and the dates**, not a "you have a
  notification". An approver should be able to decide from the mail.

`POST requisitions/<id>/remind/` is the part that does something about a
request that has stopped moving: the raiser, or anybody plant-wide, nudges the
rung holding it, and the mail says who asked. **`REMIND_COOLDOWN_HOURS` (12)
is load-bearing** — a follow-up button with no cooldown is a way to mail a
plant head eleven times in a morning, which is how a mail rule gets written and
the whole tool stops being read. `canRemind` on the row is the same answer the
endpoint gives, so the button is hidden rather than retried.

### Expiry is a fact about today's date, never a status

`Requisition.is_expired()` is approved **and** past `to_date`. There is no
EXPIRED status and there must not be one: a stored status would need something
to come along and change it, and nothing runs on a schedule here. The list
filter `?status=expired` is therefore a date filter, and it excludes requests
where everybody joined — an approval that ran out with the people hired is a
finished job, not a loose end.

`Requisition.filled_at` dates HR's record of a joiner, which is what makes
"approved to joined" answerable at all. **It is cleared when the figure is set
back to nought**: recording nil is a correction, and stamping it would date the
hire to the day somebody fixed a typo.

### Who joined, and why there are no leavers (`manpowerplan/movement.py`)

`GET /movement/`, behind `VIEW_ANALYTICS`, scoped like everything else. Joiners
per month over 18 months, tenure bands, the departments that grew, and the most
recent joiners by name — read from `PortalUser.date_of_joining`, cached 30
minutes.

**There are no leavers and there cannot be, and the screen says so.**
`sync_employees` asks HRMS with `EmpStatus: Active`, so somebody who leaves
stops arriving and is marked inactive; **no date of leaving exists anywhere in
the portal**. `updated_at` moves whenever any field changes, so an attrition
figure built from it would file a departure in whichever month HRMS last
corrected a designation — wrong in a way nobody could see. `leaversKnown` is
always `False` and the panel explains it, which is also the only thing that
will ever get the field added in HRMS.

Three more things it will not guess:

- **A blank joining date is counted (`noJoiningDate`), never dropped.**
  Dropping those rows would quietly shrink every tenure band on the screen.
- **A joining date in the future is not on the floor yet** — HR enters joiners
  ahead of time — so it is in no band and no month until it arrives.
- **`basis` is `directory`, which is not the plant.** Most of the 271 contract
  workers in the signed budget have no intranet account, so every figure here
  is a floor and the screen prints that.

### The named roster (`manpowerplan/people.py`) — the 400 nobody else can see

`BudgetLine` says a sub-department is allowed nine contract workers.
`RosterEntry` says **which nine**, by employee code, and that is a different
kind of fact — which is why it is a different table. A budget line is a number
somebody signed; a roster entry is a person who either is or is not on the
floor this morning, and being able to ask the punch feed that question is the
whole value of holding it.

**Most of these people are invisible to every other tool here.** Measured
against the live portal: 664 accounts, of which 526 are `SL` (sales), 83 `HO`
and only **50** are the plant's `RK` codes — and **zero** carry a `C` code. The
signed sheet carries those 50 plus roughly four hundred C-coded contract
workers with no intranet account, no email and no HRMS record this portal can
see. Of eight codes sampled off the signed sheet, four were in the portal
(`RK00004/00027/00036/00197`) and four were not (`RK00055`, `RK00119`,
`C000041`, `C002548`). **The sheet is not a duplicate of HRMS; it is the only
record of most of the plant.**

Two sources, kept apart on purpose, and the separation is the whole design:

- `source=DIRECTORY` rows are generated from `accounts.PortalUser` by
  `sync_from_directory()` (`manage.py sync_roster`) and can be regenerated at
  will. A sync deletes **only its own** stale rows.
- `source=SHEET` rows come from the signed workbook via
  `manage.py import_roster <file.xlsx|csv>`. They are the only record of the
  contract workers **and** a point-in-time document with a signature on it, so
  a directory sync never touches them — `MANUAL` rows are protected the same
  way, since each exists because somebody knows something HRMS does not.

**A disagreement between the two is shown, never resolved.** `conflicts()`
reports codes whose sheet department and directory department differ, and
nothing moves. Which of the two is right depends on what changed and when.

- **`present` is `None` everywhere when the punch feed is partial**, not 0. A
  roster of four hundred people all reading absent is a far worse lie than an
  honest blank, and `punchFeedPartial` is on the response so the screen can
  say which it is.
- **`sheetLoaded` is on every answer.** False means the roster is the directory
  alone — the on-roll population — and the screen prints that rather than
  presenting a short list as the plant. It is the one caveat somebody would
  otherwise read straight past.
- **The directory's spelling of a name wins** where the code matches an
  account: the workbook is a transcription of a scan and this is a colleague's
  name. `nameConfirmed` is true only where the directory confirms it or
  somebody ticked it.
- **A code-less row carries `NULL`, not a blank, and that is load-bearing.**
  The Filling list has three Pooja and two Rekha with no codes at all, so
  `(fy, code)` has to let several of them through. It shipped in `0005` as
  `UniqueConstraint(..., condition=~Q(code=''))` and **MySQL silently did not
  build it** -- applying it on QA printed `models.W036: MySQL does not support
  unique constraints with conditions. A constraint won't be created.` The
  protection existed on SQLite here and on neither server, and the local test
  proving a code could not be used twice was proving something about SQLite.
  `0006` drops the condition and makes the column nullable: NULL is distinct to
  a unique index on every backend. `tests_roster.py` now asserts that **no
  constraint on this model is conditional**, which is the only part of it a
  developer machine can check. Add this to the MySQL/SQLite list above:
  **a conditional constraint is not an error on MySQL, it is a no-op.**
- `import_roster` **refuses a row whose department matches nothing** and prints
  the spelling with a count — filing forty people under the nearest name is the
  one failure this tool exists to make visible. Same for a row with neither a
  code nor a name: there is no person there. It never deletes; re-running
  replaces a row with the same code, so the workbook can be loaded a few pages
  at a time. `--replace` clears the FY's sheet rows first, `--dry-run` writes
  nothing.
- A code-less row is matched on `(fy, name, department, sub_dept)` instead,
  which is the best that row allows and keeps a second run from duplicating it.

`GET /roster/` is behind `VIEW_PEOPLE` and scoped like every other read. The
punch times are **not** additionally gated on `VIEW_ATTENDANCE` as the
workforce board's are: this returns a present/absent fact for the day, not a
clock time measured against somebody's shift. The conflict list is added for
`MANAGE_BUDGET` only — it is a data-quality list for whoever fixes HRMS, not
something a supervisor can act on.

### The export asks the same two questions the screen does

`?what=workforce` is a board of named people, so it needs `VIEW_PEOPLE` on top
of `EXPORT`, and the punch columns need `VIEW_ATTENDANCE` on top of that — a
download button is the commonest way round a rights layer. Every CSV now
**starts with a UTF-8 BOM**: Excel on Windows decodes the bytes as
Windows-1252 without it and ignores the charset on the content type. Empty
cells are empty, never an em-dash — a dash is text sitting in a numeric column
and SUM over it answers `#VALUE!`.

### What moves after an approval, and what never moves

`Requisition.filled` is the only number in this app that changes after
approval — HR's record of how many of the approved people actually joined,
capped at `count` and refused to the raiser (a department declaring its own
vacancy filled is the one claim HR needs to own). Without it an approved
request looks identical on the day it is signed and six weeks later when
nobody has been hired.

`BudgetView` can correct a signed row, and **it is a correction mechanism, not
how extra people are granted** — it demands a reason, logs the old value beside
the new one, and leaves `adds_up` false rather than tidying a row that no longer
reconciles. `Requisition.priority` and `shift` are new and carry the paper
slip's own two questions.

## UPLIFT Stars (`nominations/`) - every employee, the eight values

**The product is called UPLIFT Stars**, with no "APIS" in front of it (asked
for on 29-12-2026; it shipped as "APIS UPLIFT Stars" for one release). It was
"Nominations", and every string a user reads now says UPLIFT Stars -- the sidebar, the page, the
`AppKey.NOMINATIONS_RESULTS` label. The internal names deliberately do not:
the Django app label `nominations`, every table it owns, the
`/api/nominations/` routes, the `'nominations'` view id and the AppKey
**value** `'nominations-results'`. Renaming the AppKey value would have to
rewrite the `app_access` of every granted account on a live install, for no
visible gain, so it stays -- the same decision as `roompulse` / Help Desk.

### The round has a name, or it has none -- never a calendar month

`period_label(month)` is the one place this is decided and it returns
`Cycle.title` or `''`. **It never builds a label from the key.**

The page printed "December 2026" in the hero, the tab, the form heading and
six sentences, because the label was `strftime('%B %Y')` over the month key.
That is a statement about the activity and it was the wrong one: this is a
company-wide exercise somebody opens and closes, not something that happens
every December. A super admin names a round; until one does, the screens
leave the period out of the sentence entirely rather than inventing one.

`_for()` / `_in()` build `' for <name>'` / `' in <name>'` or `''`, so one
sentence reads correctly either way. The frontend has the same three
helpers and the same rule. The two `log_activity` summaries are the
exception and fall back to the raw key: an audit line has to say which
round, and `''` there would be useless.

`_months()` still carries `key` beside `label`, because the admin picker has
to tell two unnamed rounds apart. An employee never sees that list.

### `current_round()` -- which round is live, and how a second one is started

**An open cycle wins over the calendar.** The live round used to be
`this_month()`, which made a second round impossible to run: a December
round closing on 5 January moved itself to an empty January round at
midnight on the 31st, and announcing one left no way to begin the next.

A cycle takes over only if it has dates, is inside them, and has **not** been
announced; newest key wins where two overlap. All three narrowings matter --
a row with a title and no dates is "open" by the no-row rule, so without the
dates test every round ever named would be a candidate forever, and an
announced round is finished. With no dated cycle it returns `this_month()`,
exactly what the tool did before cycles existed, so an install that has set
no window sees no change.

`_form`, `MyNominationsView.put`, `_months()`, `_month_param()` and
`CyclesView.get` all read it. `CyclesView.get` also returns `currentRound`
so the admin screen can mark which row is live.

**A round is created by `POST cycles/` with any `YYYY-MM`,** future months
included -- that is how the next one is started, and the Setup screen's
"Start a new round" button is the only thing that was missing. The key is
an identifier, not a date anybody reads. **One round per key, so two rounds
inside one calendar month is not possible today**; widening `Cycle.month`
and `Nomination.month` past 7 characters is what that would need.

### TWO steps, two activities, two winners

Asked for on 29-12-2026 and it is the shape of the whole tool now:

| | Step 1 | Step 2 |
|---|---|---|
| what is sent | 2-10 colleagues, values, a reason each | one promise for the year |
| when | first | **only once step 1 is sent** |
| entering it | everybody | asked yes/no, their choice |
| endpoint | `PUT me/` | `PUT resolution/` |
| the winner | `value_winners()` + `group_winners()`, **counted** | `ResolutionAward`, **recorded** |

**The order is enforced on the server, not rendered by the page.**
`ResolutionView.put` refuses until the round has a nomination from that
person, so step 2 cannot be reached with a crafted request and there is no
such thing as a participant who took a resolution and nominated nobody.

**`Resolution` is an ANSWER, not necessarily a promise.** `joined` records
what they said when asked; a declined row has `joined=False` and blank
`text`. Storing the no is what stops the page asking forever and what makes
"answered" a different figure from "took one" -- three states, which the
participation payload and the Taking part screen both carry.

**A decline can be changed; a promise cannot.** `locked` is
`Resolution.took_one` (joined **and** text), never the bare existence of a
row: somebody who said no in the morning may take one after lunch, but a
submitted promise is sent once exactly like the nominations.

**Step 2's winner cannot be computed and must not be faked.** Nothing in
this database can rank one colleague's personal promise above another's --
nobody votes on them. So `ResolutionAward` is a **minute of a meeting**: a
super admin records who the March town hall chose, optionally why, and the
row keeps `decided_by_name`. That is the whole reason it is a table and not
a `kept_it` boolean on `Resolution`; the boolean would have been the tool
forming a judgement about a colleague, which is the line this keeps. Rules:

- Several winners a round, never the same person twice.
- **Only somebody who actually took one may be awarded** -- a winner with no
  promise under their name is the one thing the board exists to show.
- **Allowed on an announced round**, unlike `clear/` and `reset/`: the town
  hall is in March, months after the counts went out, so refusing it there
  would make the award unrecordable.
- Reversible, and both directions are logged.

**The award is published; the promises are not.** `resolution_step(month,
with_text=)` follows the same switch as `by`: an employee reading an
announced round gets `awards` (being named IS the announcement, and the
winner's own words are the reason) and an empty `people`. The full list
stays with the grant.

The .xlsx gained two sheets for it -- `Step 2 - resolutions` and
`Step 2 - the award`, the second naming who recorded it.

Migration `0005_resolution_step` adds `joined`, widens `text` to blank, and
creates `ResolutionAward`. **Hand-pinned to `accounts/0023_wish`** -- the
generator reached for the untracked local accounts id-drift migration again,
exactly as it did for `0001`, `0003` and `0004`.

### What the launch plan asks for, and what each one cost

The first build predated the plan ("APIS UPLIFT Stars 2026 - Action Plan &
Launch Kit") and four things in it were missing. All four are now in:

- **`MAX_NOMINEES`, currently eight.** It has been six (a guess predating
  the plan), then ten (the plan's own wording), and was set to **eight** by
  request on 29-12-2026. Every screen mirrors it off the form payload and no
  test writes the number, so each of those changes was one line -- keep it
  that way.
- **`Nomination.reason`** -- "add one line on what they did". **Optional**,
  because a nomination without one is still a nomination and refusing it
  would cost more nominations than the reasons are worth. Over-long is
  **cut, not refused**, for the same reason: the send is once and must not
  be lost to a long sentence.
- **`Resolution`**, its own table. One per person per round, **required to
  send**, with the author snapshotted like the nominations. It is deliberately **not a
  column on `Nomination`**: a nomination is about a colleague and there are
  several, a resolution is about yourself and there is one, so hanging it
  off a nomination row would make "whose resolution is this" depend on
  which colleague was saved first -- and `cycles/clear/` would throw the
  promise away with the nominations. **A missing or over-long resolution is
  refused before anything is written**, so neither can cost somebody their
  one send.

  **It was briefly a required field on this form and is not any more** -- it
  is step 2, above. The required rule lasted one release before the two-step
  shape replaced it: what is optional now is *entering* step 2, and inside it
  a yes still needs words. `PUT me/` **ignores** a `resolution` key rather
  than refusing one, so an older bundle still nominates instead of being
  told off for a field that used to be mandatory.

  There is no "kept it" flag and there must not be: the March town-hall
  gift is decided by people, and `ResolutionAward` records their decision
  rather than the tool forming one.
- **Sales / Head Office / Plant Stars** (`STAR_GROUPS`, `group_winners`),
  beside the eight value winners. Same two rules as `value_winners`: a tie
  returns everybody tied, and an empty group still renders.

**The group comes from the employee code, never the location column.** The
attendance tool had to make this call and the measurements are the reason:
of 83 HO-coded people only 40 carry location `DELHI-HO`, 29 are blank, and
location `DELHI` is mostly field sales. `NA` is head office too. **Plant is
the remainder, not a prefix list** -- the signed roster carries RK and C
codes and four hundred people the portal has never seen, so a list would
quietly drop whoever HR codes differently next, and everybody must land in
exactly one Star.

### The pulse -- the one thing published WITHOUT the grant

`pulse(month, user)` rides on `_form`, so every employee sees how the round is
going on the page they nominate from (asked for on 30-12-2026, "so that it
inspire EMP to fill ... everyone fill it early"). It is the only participation
this app shows outside `NOMINATIONS_RESULTS`, so what it may carry is short:

- company `eligible` / `sent` / `share`, and `today` for momentum;
- the top five departments by share, each with its own counts;
- the reader's own department, in or out of that five.

**No names, no picks, no reasons, no resolutions, and no list of who has not
sent.** That last is the one somebody will reach for next and it is a public
list of colleagues to chase.

**`PULSE_MIN_DEPT` (5) is the privacy rule, not a tidiness rule.** A department
of one reading "1 of 1" says that named person nominated; two at 50% narrows it
to a pair. Under the floor a department is counted into the company total and
ranked nowhere -- **including the reader's own.** The tempting exception there
is "they know their own team", and it leaks: in a team of three, "1 of 3" where
you are the 1 tells you about the other two. `mine.ranked` is false and carries
a name and nothing else; the page prints the reason in plain words.

**There is deliberately no bottom five.** Ranking the leaders is an invitation;
naming the stragglers is something done to people, was not asked for, and a
department at the foot is usually one whose people are on a plant floor rather
than at a desk.

It also carries **which values the company is mentioning** (asked for on
30-12-2026), and two things about that are not presentation choices:

- **The denominator is nominations, and the shares do NOT add up to 100.**
  Every card ticks up to `MAX_VALUES`, so a value's share is "this share of
  nominations mentioned it". The page draws bars and must never draw a pie or
  a stacked bar: the parts are not parts of one whole and either would state
  something false. Label it "of nominations" -- a bare "42%" reads as 42% of
  people.
- **`PULSE_MIN_VOICES` (5) gates it, counted in PEOPLE not rows.** A round
  with one sender showing "Integrity 100%" is that person's own ticks read
  back out, and one enthusiast sending eight nominations is still one
  opinion. Under the floor the list is **empty, never partial** -- a board
  missing three values reads as those values having no mentions.

It is tallied in Python over one `values_list`, never in SQL: `values` is a
JSON array and every way of asking a database what is inside one is
vendor-specific, which the portable-ORM rule above forbids -- it would pass on
SQLite here and behave differently on the MySQL both servers run. A round is
at most ~5,600 short lists and the whole block is cached.

Two more things that are load-bearing:

- **It is three aggregate `GROUP BY`s, never `participation()`.** This runs on
  every page load for every employee; `participation()` walks all ~700
  directory rows and every nomination to build what one admin screen needs.
  The department of somebody who sent comes from `nominator_department`, the
  **snapshot**, for the same reason the results read it -- a transfer must not
  move a nomination between departments after the fact.
- **The 60-second cache is dropped by `pulse_changed(month)`** on every write
  and delete (`PUT me/`, `cycles/clear/`, `cycles/reset/`), called before
  `_form` builds the answer. Without it the band is stale at the two moments it
  matters: the instant somebody sends -- when seeing their own send move the
  figure is most of why it is on the page -- and just after a reset, when it
  would go on counting rows that no longer exist.

### What an announced round publishes, and what it does not

`with_by` is the one switch and three things ride on it, for one reason:
the counts and the winners are the announcement; everything in somebody's
own words is not.

| | the grant | an employee, announced round |
|---|---|---|
| counts, value winners, the three Stars | yes | yes |
| `by` (who nominated whom) | yes | **no** |
| `reason` (what they did) | yes | **no** |
| `resolutions` | yes | **no** |

All three are dropped **on the server**, so a reader of the network tab
learns no more than a reader of the screen. A reason names a colleague and
says what they did in the nominator's own words; a resolution is a personal
promise. Neither was ever part of what gets announced.

The .xlsx (grant-only) has five sheets: Value winners, Sales/HO/Plant Stars,
By nominee, Every nomination (with the reasons), Resolutions. It downloads as
`UPLIFT-Stars_<key>.xlsx` -- the **round key**, not the title, because a file
is filed by something that sorts and is unique and a title can be blank or
repeated.

**Everything the grant is sent is also drawn on a screen.** The resolutions
reached the browser and went nowhere for a release -- typed, sent, exported,
and rendered by nothing, so the only way to read the list the March gift is
decided from was to download the workbook. `ResolutionsPanel` on Results is
that list now. Anything added to the payload owes itself the same check.

### A text field holds text, never `str()` of what arrived

`_text(v)` is the one coercion for `reason` and `resolution`: the value if it
is a string, `''` otherwise. **Never `str(v)`.** Both fields are read by
people -- a reason at the review, a resolution at the March town hall -- and
both go into the .xlsx, and `str()` turns a JSON list, object or boolean into
its Python repr and stores that. A resolution of `["x"]` was saved, with a
200, as the five characters `['x']`; `true` was saved as `True`. Dropping to
`''` then lands the resolution on the required check, which is the right
answer. Found by auditing on 29-12-2026, not by a report.

A nomination row must also **be** an object: `(row or {}).get('id')` only
guards null, so a bare string or number in the list reached `.get` and raised
an unhandled `AttributeError` -- a 500 where the answer is a 400. No page of
ours sends either shape, which is exactly why the server has to be the one
that refuses them.

### Django admin covers all three tables

`Nomination`, `Cycle` **and** `Resolution`. The last was missing for a
release, which mattered more than the other two: a resolution is now required
to send, the March gift is decided from the list, and the only other way to
read one is the .xlsx or the results screen -- both behind the results grant.
The snapshot columns are what is listed, because they are what the results
and the Excel read.

### The endpoints

`/api/nominations/me/` (GET the form, PUT the round's set),
`/people/?q=` (active directory, never yourself, 20 at most),
`/results/?month=` and `/results/download/` (.xlsx, two sheets).

- **The form is open to every signed-in employee, with no AppKey** (like
  Wishes); the frontend's `mayOpen` lets `'nominations'` through for that
  reason. **The results are granted**: `AppKey.NOMINATIONS_RESULTS`, or a
  superadmin - they say who nominated whom.
- The rules live in `nominations/models.py` and the server is the authority:
  **2 to 6 colleagues** a month (`MIN_NOMINEES` / `MAX_NOMINEES`), **1 to 4
  values** each (`MAX_VALUES`) from the 8 in `VALUES` (UPLIFT + Commitment +
  Creativity), nobody twice (unique constraint per month), **never
  yourself**, only active directory people.
- A month is the IST calendar month (`'YYYY-MM'`); only the current one can
  be edited, and **saving replaces the month's whole set** in one transaction.
- Migration `nominations/0001` depends on `accounts/0023_wish` **by hand**:
  the generator on one laptop picked an untracked local accounts migration,
  which QA does not have. Check that dependency if it is ever regenerated.

### Both people are snapshotted, and that is what the results read

`Nomination` keeps `nominee_name/code/department/designation` and
`nominator_name/code/department` beside the two foreign keys, written by
`models.snapshot()` on every save. Migration `0002` adds the columns and
**backfills the rows that were already there** — without that step a month's
results would be a table of blank names for exactly the rows that came first.

**The FKs alone made a past month's results a live query against today's
directory.** `results()` read `n.nominee.name`, so an HRMS rename or a
transfer silently rewrote a month that had already been announced: the Excel
sent to P&C in January would disagree with the screen in March and neither
would be wrong. `on_delete=CASCADE` is the sharper end of the same problem — a
deleted account takes a closed month's rows with it. This is why
`accounts.Wish` snapshots `sender_name`, and the reason is stronger here,
because this table is read, exported and announced months later.

Both halves are load-bearing and neither replaces the other: the snapshot is
what the results and the Excel read, the FK is what the uniqueness rule and
"my own nominations" need. `_snapshot_person()` falls back to the live row
only where a column is blank. A re-save rewrites the snapshot, which is right
— saving replaces the month's whole set, so those rows are new ones.

### Participation is a different question from results

`GET /participation/` (same `NOMINATIONS_RESULTS` grant) answers how many
people **took part**, which the results cannot: somebody who nominated nobody
leaves no row behind, so a share computed from the results counts only the
people who took part and always reads 100%.

**The ~50 people HRMS holds no email address for are counted apart and never
listed as yet to nominate.** They cannot sign in, so putting them on that list
produces a reminder list naming colleagues nobody can chase. They can still
*be* nominated. The screen says all of this; the fix is an address in HRMS.

`GET /departments/` **is gone** -- it listed the directory's departments with
head counts, back when the picker was browsed by department — a search box with nothing
typed into it is what makes a directory of 664 feel empty, and most people
cannot spell the name of a colleague two plants away. Browsing one department
is capped at `BROWSE_LIMIT` (250) rather than the search's 20: it is a known,
bounded list somebody reads to the end.

**There are no employee photographs anywhere in this system.** HRMS sends no
photo field, and the only photos the portal holds are on
`accounts.TreeProfile`, keyed by an org-chart slug that cannot be joined back
to an employee code. The page draws initials on a colour derived from the
employee code and says so, rather than implying a missing picture.

### Cycles: the window, and who may read a result

`Cycle` is one row per month — `opens_on`, `closes_on`, and `announced_at`.
Migration `0003` creates it and touches nothing else.

**A month with no `Cycle` row is open, with no closing date.** That is how
the activity behaved before cycles existed, so applying the migration changes
nothing and nobody is locked out by a table that happens to be empty. A
superadmin opts into the control by creating a row; absence is not a closed
door, and a closed door should never be something nobody chose. A row with a
title and no dates is open too — setting a name must not accidentally shut
the window.

**The window is enforced on `PUT me/`, not on the page.** A tab left open
since yesterday would otherwise still save. `closes_on` is inclusive.

**Three answers to "may I read the results", not two** (`_may_read_results`):

- the `NOMINATIONS_RESULTS` grant or a superadmin — any month, in full;
- every signed-in employee — an **announced** month only, and **without the
  `by` list**;
- anybody else — 403.

`by` is dropped **on the server** (`results(month, with_by=False)`), not
hidden on the page, so a reader of the network tab learns no more than a
reader of the screen. The counts are what gets announced; who nominated whom
was never part of it. The .xlsx stays grant-only for the same reason.

**Announcing is superadmin only, and deliberately not a new `AppKey`.**
Deciding when the company sees a result is an administrator's act; the
results grant lets P&C read the standings early, which is a different
question with its own answer. It is reversible — the commonest reason to
announce is a mistake about which month — and both directions are written to
`ActivityLog`.

`CyclesView.get` lists every month that **has nominations**, not only months
with a row, so a month somebody nominated in before cycles existed can still
be given a window and announced.

### The winner of each value

`value_winners()` returns all eight values with the most-nominated person for
each. Two rules:

- **A tie returns everybody tied, with `tied: true`.** Two people on four
  Integrity votes is a real outcome and the screen has to say so. Breaking it
  by sort order would hand somebody an award the data does not give them, and
  nothing afterwards could tell that it had happened.
- **A value nobody was nominated for returns an empty list, not an omission**,
  so all eight always render and "nobody yet" is visible.

It is the first sheet of the .xlsx, because it is the announcement.

### Sent once, and that is the whole rule

The first `PUT me/` saves the set; every later one is refused with "You have
already sent your nominations for <month>". `locked` on the form answer is
the same fact, so the page renders read-only on exactly what the server
enforces.

It used to replace the month's set. A nomination is something somebody says
about a colleague, not a draft they adjust as the month goes on — a set that
can be rewritten until the last day is really only decided on the last day.

**Already-sent beats every other refusal**, including the closed window: it
is the answer about *them*, and telling somebody the month closed when the
real answer is that they took part three weeks ago helps nobody.

Two consequences worth holding on to:

- **A refused send does not use up the go.** Too few colleagues, a missing
  value, a stale directory row — none of those write anything, so the person
  tries again. Only a 200 locks.
- **A snapshot is written once and never rewritten**, which is the point of
  it: the record is of what was true when somebody said it.
- **There is no unlock.** Nothing in the tool can clear one person's
  nominations; a mis-click is a Django-admin delete of their rows for that
  month. The page confirms before sending, which is the only thing standing
  between an employee and a one-way door.

### `participation/` carries every person and what they sent

Not a tick but the submission: each eligible person arrives with
`submitted`, `sentAt` and `picks` (the colleagues and the values, read from
the **snapshot**, so a closed month still reads correctly). One payload, and
the screen filters it — a search can never disagree with the counts above
it.

### The picker browses names, not departments

`GET people/?all=1` returns the whole active directory in one answer
(`ALL_LIMIT`, a ceiling rather than a page) and the browser filters it.

Two reasons it stopped being department-first: people think of a colleague
by their **name**, and the HRMS department column is blank on enough records
(29 head-office ones alone) that browsing by it quietly hid people.
`departments/` is gone with it — the admin screen derives its own filter
from the rows it already holds.

`?q=` is kept for anything that wants the server to match, and still needs
two letters.

### The two ways to undo, and what guards each

Sending is once a month and there is no unlock inside the form, so both of
these are superadmin-only and both are written to `ActivityLog` with counts.

**Both clear BOTH steps**, and that was a bug for one release -- reported
from use on 29-12-2026 as "the resolution is not getting reset".

- **`cycles/clear/`** deletes one person's nominations, their resolution and
  any award, so they can take part again. This is the answer to a mis-click,
  which across ~690 people happens. It cleared the nominations alone at
  first, which was right while the resolution was a field on the same form
  and wrong the moment it became a step with its own send-once lock: the
  person came back to a step 2 they could neither change nor re-answer, and
  could not even see it, since step 2 is not offered without nominations in
  the round. "They can send again" has to mean both sends.
- **`cycles/reset/`** deletes everything in a round -- nominations,
  resolutions and awards, in one transaction, awards first since they are
  about the resolutions. **The typed word `RESET` is the guard**, the same
  shape as the NPD tracker's reset. The `Cycle` row survives — its dates and
  its title are not the thing being thrown away.

  Two halves to that bug, and the second is the nastier one: **the refusal
  counted nominations alone**, so once those were gone the round answered
  "there is nothing to delete" over two full tables and could never be
  finished off. `_cycle_row` now carries `resolutions` and `awards` so the
  Setup button can enable on exactly what the server will accept.

**Neither may run while the month is announced** (`_not_while_announced`).
Deleting rows out from under a published result leaves an announcement
describing a count that no longer exists, and nothing afterwards could say
that had happened. Taking the announcement back is one press and makes the
sequence deliberate.

## S.T.A.R.S certificates (`pms/stars_certificate.py`) — the artwork IS the page

Letters Generator component #4, beside the appraisal, warning and arrears
letters. It issues the monthly "Strive to Achieve Record Sales" certificate to
sales people who beat their KPIs, for **General Trade and Alternate Channels**.

**It is built differently from the other three, on purpose.** Those are prose
on a letterhead, so reportlab lays them out from nothing. This is a designed
certificate — gold scrollwork, three brand logos, the STARS AWARD plate, six
UPLIFT discs, a foil seal, two signatures. Redrawing that in reportlab would
be a reimplementation of somebody's artwork that slowly stops matching it. So
the approved artwork is the page (`assets/stars_template.jpg`, built from the
signed-off sample with the variable slots and the National Sales Head's
signature erased) and only four things are drawn on top:

    the name   the achievement %   the month   the signature   its title

Everything else is a photograph of the approved design and cannot drift from
it. Every geometry constant is a coordinate in the 3274×2313 artwork, measured
off the sample — moving something means reading a pixel off the image, not
guessing at points.

**The channel is the dangerous field and is never guessed.** General Trade and
Alternate Channels are signed by different National Sales Heads, and that
signature is the only difference between the two certificates.
`normalise_channel()` returns `(channel, was_recognised)` and **every caller
acts on the second value**: a single create refuses, and a bulk upload refuses
the whole sheet and **names the rows**. The fallback to GT exists only so the
function has something to return. A certificate signed by the wrong head is
invisible once it is out, and there is no recalling it.

**The font is committed, and it is not Cambria.** The artwork is set in
Cambria — on every designer's Windows machine, on neither server, and not ours
to ship. `assets/fonts/Caladea-*.ttf` is the SIL OFL metric-compatible
substitute (the one LibreOffice uses for this exact purpose). Measured against
the sample: Cambria sets the citation line 1972px wide, Caladea 1975px, 0.15%
apart. `TheTypeMatchesTheArtwork` pins that, because the day somebody swaps it
for "something close enough" the overlay silently stops lining up with the
gold rule it sits on.

The rest:

- **A long name shrinks; nothing is ever dropped.** `_fit()` — same rule as
  the appraisal and warning letters.
- **No figure is invented.** A blank percentage rewords the sentence rather
  than printing `( %)`; a blank month prints nothing. `format_month` passes
  free text through untouched, so "Q2 2026-27" on the Month line is as valid
  as July 2026 — which is why `award_month` is **text, not a DateField**. A
  date column would force a quarter to be invented as the 1st.
- **The mail is People & Culture's own wording, verbatim**, not a paraphrase
  to be tidied. Only the title, name, percentage and month are filled in.
- **`/preview/` renders without saving anything** — no row, no mail — so
  proof-reading five times does not fill the history with five awards for a
  colleague who has not been told.
- **Every endpoint is behind `AppKey.OFFER_LETTERS`**, like the FSSAI and PO
  reminders and unlike the warning letters, which check the session only. One
  press mails a named colleague from the company's address and the history
  says who has been awarded what.
- `extra_fields`-style wording changes: `citation` overrides the printed
  sentence outright, so a reworded certificate needs no release.
- **The channel decides two things now, not one.** `SIGNATURE_TITLES` holds
  the post printed under the rule — `National Sales Head - GT` for General
  Trade, `Sales Head - OT` for Alternate Channels. It was part of the artwork
  and read "National Sales Head" on both samples; it is erased from the
  template (box `2150,2166..2620,2222`, fill 254 to match the other erasures)
  and drawn per channel. The right edge stops at 2620 because the navy corner
  swoosh begins at 2660, and a test keeps the longest title inside that patch.
- **Which signature belongs to which channel is an assumption.**
  `stars_sign_gt.png` came from the sample showing 105% and
  `stars_sign_alt.png` from the 104% one; nobody has confirmed which head
  covers which channel. Swapping them is one line in `SIGNATURES`.

## The Sales Performance Advisory letter — in the warning table, not a warning

`WarningLetter.warning_type = 'sales_advisory'`. It shares that table and that
whole pipeline because the flow around it is identical — upload, generate,
mail, keep a record. It shares **none of the wording**: it names the operating
standards rather than an incident, and it ends by offering support.

- **`advisory_blocks()` is one list feeding BOTH the PDF and the email.** The
  advisory is the rare letter whose mail body is the letter itself rather than
  a covering note, so there are two renderings of the same words — and two
  copies of a paragraph always eventually drift. A test walks every block and
  asserts it appears in the mail.
- **The figures live in `extra_fields`**, the column that exists precisely so
  a number can change without a migration: `review_period`,
  `improvement_period`, `min_hours`, `tc_calls`, `pc_percent`, plus `zone` and
  the five actuals below. `ADVISORY_SHEET_FIELDS` is the one tuple the sheet
  upload and the single-letter form both read, so the two cannot collect
  different things.
- **Standards have defaults; actuals have none, and that is the distinction.**
  `ADVISORY_DEFAULTS` falls back to the first letter's figures. `ADVISORY_ACTUALS`
  (`actual_hours`, `actual_tc`, `actual_pc`, `actual_aop`, `actual_compliance`)
  falls back to **nothing**: a blank prints no sentence at all. A letter about
  somebody's performance must never carry a figure nobody supplied, and `0` is
  a real and damning reading. `advisory_concern_actuals()` writes the four
  sentences; TC and PC share a bullet but are independent, so a letter holding
  one states it without inventing the other, and both are compared against
  *this letter's* standards rather than the defaults.
- **The subject is People & Culture's own**, not the warnings'
  "Private & Confidential" one: `advisory_subject()` gives
  `Sales Performance Advisory & Expectations Letter -SL00123 (North)`, from the
  employee code and `extra_fields['zone']`. Either identifier can be missing
  and it still reads properly — an empty bracket or a dangling dash in a
  subject line looks like a badly generated mail.
- **Two Excel templates, not one.** `GET warning-letter/template/` gives the
  warning sheet; `?type=sales_advisory` gives the advisory's, with the zone,
  the two periods and the four actuals and **no incident columns** — it has no
  incident. One sheet served both for a release and was reported as
  confusing on 02-01-2027. The same pass dropped **Function, Grade, Cadre and
  Date of Joining**, which were collected, stored and printed by nothing.
  `HEADER_MAP` still understands all four, so an older filled sheet still
  uploads, and a test proves every column either template prints is a key
  that map knows — a renamed column does not fail, it silently stops feeding
  the letter.
- **The defaults are the first letter's figures, not company policy.** 45 TC
  calls, 60% PC and 8 hours are what the Q1 2026 letter said. Nothing here
  should be the reason a standard goes out of date in writing. All three are
  in `HEADER_MAP` and `ADVISORY_SHEET_FIELDS` but **deliberately not columns
  on the template** -- they are identical on every row of a run and HR asked
  for fewer boxes. A quarter that has moved one adds a column named `Min
  Hours`, `TC Plan` or `PC Plan` and it is read; the help sheet says so.
- **The uploader works out which template it is reading, from the COLUMNS**
  (`sheet_default` in the upload view) -- the advisory sheet carries the
  periods and the actuals and none of the incident columns. That answer is
  the fallback for a Warning Type cell that is blank or misspelt, and it is
  the whole safety of a bulk advisory run. `_normalise_warning_type` used to
  default to `'first'` whatever sheet it was reading, so **one typo turned an
  advisory into a First Written Warning** -- disciplinary heading, "such
  conduct is not in line with the standards of discipline", a Private &
  Confidential subject, mailed to a colleague the letter exists to encourage.
  Found by auditing the bulk path on 02-01-2027, before the first real run;
  two of three rows on a generated template became warnings. The sheet NAME
  is not used, because it is the first thing anybody renames. A misspelling
  is no longer printed as the heading either, and `_known_warning_type` is
  what lets the upload **name every row it fell back on** -- silently being
  right most of the time is what made this survive review.
- **The upload says when a row already has a letter of that kind dated the
  same day.** Nothing stops the same sheet being uploaded twice and the
  second run is indistinguishable from the first: two copies of a letter
  about somebody's own performance, visible only in the history afterwards.
  **Reported, never refused** -- a corrected letter or a bounced address is a
  legitimate re-send, so this is the sentence that makes an accident visible
  before the mails go, not a rule that blocks the deliberate case.
- **The advisory's attachment is `<CODE>_Advisory <date>.pdf`**, and the PDF's
  own title follows (`_warning_filename`, and `generate_warning_letter_pdf`'s
  `title=`). It is mailed to the person it is about, who reads the filename
  before the letter, and `_Warning` contradicts both the letter and its
  subject line.
- **The PDF still prints "Private & Confidential" in red on the advisory.**
  That is the one place the two halves disagree: the mail subject drops it
  deliberately, the page keeps it. Left as it is because it is People &
  Culture's wording to decide, not a defect to fix quietly -- raised with
  them on 02-01-2027.
- **A title is dropped, never guessed.** No salutation means "Dear Saurabh
  Awasthi"; the placeholder `Mr./Ms.` counts as none. Guessing somebody's
  title from their name gets it wrong in writing, from the company, in a
  letter about their performance.

**Both of these go out from the HR letters account**
(`OFFER_LETTER_EMAIL_HOST_USER`), the one the offer and arrears letters
already use. The S.T.A.R.S sender is deliberately **not** overridable: one HR
app password is one thing to rotate, and a second would sit unused until the
day it expired unnoticed and only the certificates stopped sending.

## My ID card (`idcard/`) - own card only, photo kept off media/

`/api/idcard/me/` (GET, PATCH), `/api/idcard/me/photo/` (POST, DELETE). The
person always comes from the session - **no endpoint takes an employee
code**. Any signed-in employee; deliberately no AppKey (like Wishes).

- Name, code, department, designation, joining date: from the directory,
  read-only. **HRMS gives no blood group or emergency number we can rely
  on**, so the person enters them (`IdCardDetails`); `BloodGroup` is now also
  asked of HRMS (unproven on this tenant) and used only when the person has
  not entered one. Mobile is the HRMS office number unless they enter one -
  `PersonalMobileNo` is still never stored from HRMS.
- **The photo is a BinaryField, not a file under `media/`**: everything there
  is served to anyone with the link, and this is a face beside a name and a
  code. Any upload is re-encoded by Pillow to a 420x540 JPEG (EXIF-upright,
  centre-cropped to the passport ratio, ~50 KB); anything Pillow cannot read
  is refused, 8 MB max.
- **HR can make or correct anybody's card** from the tool, behind the same
  grant: `GET directory/?q=` (active people, with `card` none / started /
  complete), `PATCH people/<id>/`, `POST|DELETE people/<id>/photo/`. These
  go through the same `save_details()` / `save_photo()` as the employee's own
  `/me/` endpoints, so the rules cannot differ; the employee sees the result
  on their own card. Only active directory people - nobody off HRMS.
- **Only complete cards reach the Identity Cards tool**, by request:
  `views.complete()` - photo, blood group, emergency number and mobile, as
  printed (an HRMS blood group or work number counts). The list, its counts
  and the Excel all go through `_filtered()`, which returns the complete
  cards and only a COUNT of the rest (`counts.incomplete`).
- **Identity Cards tool** (`AppKey.IDENTITY_CARDS`, superadmin or granted):
  `/api/idcard/all/?from=&to=&q=` lists every complete card with a
  84x108 thumbnail (cached per photo version; full photos for everyone would
  be tens of MB), counts over the whole filtered set, newest first, capped at
  1,000 rows. The dates are the day the card was last saved (`updated_at`),
  as an IST-midnight range - never `__date`. `/api/idcard/people/<id>/` is
  one person's full card for viewing and download.
  `/api/idcard/all/download/` takes the **same filters** (one `_filtered()`
  for both) and returns an .xlsx of every matching card, **not capped** at
  1,000, with each photo embedded in the first column; the filename carries
  the date range (`Identity-Cards_<from>_to_<to>.xlsx`).
- **Reset** (`POST /api/idcard/reset/`, `{"confirm": "RESET"}`) deletes
  **every** `IdCardDetails` row - photos and entered details, complete or
  not - so everybody starts again. **Super admin only** (the tool grant is
  not enough); `all/` says `canReset`. Directory data is untouched; the
  counts go to the activity log. Cannot be undone.
- Migration `idcard/0001` depends on `accounts/0023_wish` **by hand**: the
  generator picked the untracked local `0024_npd_manager`, which would fail
  on QA. Check that dependency again if it is ever regenerated.
