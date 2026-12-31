# Shiftlog

At 06:01 the label service account locks. Twenty seconds later the packing station stops responding. A second check fails a minute later. Is that a second incident? What should the incoming shift check first?

Shiftlog turns a small CSV replay into a local incident queue. A technician can inspect the evidence, record a decision, reopen a case and download a handover for the next shift. All stations and log entries in this repo are fictional.

## Run it

Download and extract the repo, then open a terminal in the folder with `desk.py`. Use Python 3.10 or later. The desk uses only the standard library.

```sh
python desk.py
```

Open [127.0.0.1:8765](http://127.0.0.1:8765). Stop the server with Ctrl+C. To try the demo without keeping notes, start it with `python desk.py --db :memory:`.

## Walk through the shift

1. Open **PACK-04 #106**. Events 106 and 107 belong to the same outage because there was no recovery between them. The 4740 lockout makes this the first case to review.
2. Enter a note and choose **Start investigation**. Refresh the page to check that the note survived.
3. Search for **PACK-03**. A heartbeat returned between the two missed checks, so the desk keeps two separate cases. Confirm the earlier recovery, start that investigation and resolve it with a second note.
4. Choose **Download handover**. The report includes all open cases, even those hidden by a filter. Resolved cases stay in the history.

An example handover for the first case, in Swedish:

> PACK-04 tappade kontakten 20 sekunder efter kontolåsningen. Ett andra försök misslyckades också. Kontrollera vilket konto etiketttjänsten körs under och jämför med tjänstens egen logg. Bekräfta sedan med en provutskrift.

## How the replay works

| Priority | Observed condition |
| --- | --- |
| P1 | No recovery recorded and a lockout on the same station in the five minutes up to and including the first failed check |
| P2 | No recovery recorded and no matching lockout |
| P3 | A recovery was recorded. A technician still needs to confirm the outcome |

The five-minute window is a lab assumption. Station and time alone cannot establish that the account belonged to the failing process. A lockout on DESK-01 therefore never raises the priority of PACK-03. Authentication events alone do not open outage tickets.

[events.csv](events.csv) contains 12 normalized events. Each station represents one monitored service. Use unique IDs, whole-second ISO timestamps with UTC offsets and one of `offline`, `online`, `bad_password` or `lockout`. Identical duplicates collapse. Conflicting IDs fail the import. Equal timestamps sort by ID as text.

The Python server sorts the replay and serves JSON at `GET /cases`. Each `POST /cases` carries a case ID, revision and note. SQLite serializes writes. A stale revision gets HTTP 409 so two tabs cannot silently advance the same case twice. Replay times come from the CSV. Note timestamps use the current UTC clock.

The default database stores the input and journal locally. To change the input use a separate database, for example `python desk.py --csv other.csv --db other.db`. Keep databases, exports and real logs private.

## Checks and boundaries

Run `python -m unittest -v` for the replay, SQLite and HTTP tests. [GitHub Actions](https://github.com/ajdrus-sec/shiftlog/actions) also runs [a Chrome test](browser_check.py) with Playwright, including the downloaded report and a narrow viewport.

This is a small, single-operator lab on loopback. It has no user authentication or live plant connection. It takes normalized CSV rows and cannot read raw EVTX files. A case marked resolved records an operator decision. It does not change the underlying machine.
