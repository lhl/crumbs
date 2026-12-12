# Prepare a local travel mail archive

[msgvault](https://www.msgvault.io/docs/setup/) can import selected email files into a private local archive. This workflow uses an isolated directory and requires no login. Choose travel and booking messages before importing. The archive can contain raw mail, addresses, payment information and attachments. Keep it off public web servers and out of Git.

## Set up the tool

Crumbs development checks used the [msgvault v0.27.0 release](https://github.com/kenn-io/msgvault/releases/tag/v0.27.0) on Linux amd64. Download the release for your platform. Verify the download against the matching entry in `SHA256SUMS` before extracting the executable. Follow the [setup guide](https://www.msgvault.io/docs/setup/) for platform requirements.

The examples use a private executable at `data/tools/msgvault/msgvault` and a **new** archive at `data/msgvault/` in the checkout. If you already use msgvault, keep this archive separate. The migration command initializes or updates the chosen database.

```sh
umask 077
mkdir -m 700 data/msgvault
mvtool="$PWD/data/tools/msgvault/msgvault"
vault="$PWD/data/msgvault"
"$mvtool" --home "$vault" --local --no-log-file version
"$mvtool" --home "$vault" --local --no-log-file migrate
"$mvtool" --home "$vault" --local --no-log-file schema-version --database
```

The tested release reported schema 63. The database is `data/msgvault/msgvault.db`. No messages are required for initialization.

## Import selected files

Put chosen `.eml` files under `exports/travel-mail/Travel.mailbox/`. The [local import command](https://www.msgvault.io/docs/cli-reference/) expects a parent directory containing folders with the `.mailbox` suffix. In the same shell, run the following commands.

```sh
"$mvtool" --home "$vault" --local --no-log-file import-eml exports/travel-mail \
  --identifier travel --no-default-identity --no-attachments
"$mvtool" --home "$vault" --local --no-log-file daemon stop
```

The tool can start a local daemon on demand. Stop it after the import, including if the import failed. `--no-attachments` skips separate attachment files. Raw MIME may still include the attachments. Message search results can include names, addresses and snippets. Treat those results and daemon logs as private too.

## Verified storage behavior

A generated three-message archive produced one match on a combined sender and subject search. For that message, the CLI’s `export-eml` output and the uncompressed SQLite payload were byte-for-byte equal to the generated file. The tested archive joins `messages.sender_id` to `participants.id` and `message_raw.message_id` to `messages.id`. The raw row used MIME, zlib compression and encryption version zero. Other releases or sources can differ.

## Import booking plans into Crumbs

Make a private rules file such as `exports/booking-rules.json`. Choose domains and phrases that match your own provider’s confirmations, changes and cancellations. Replace the fictional values below. Each rule requires **both** an exact sender domain and a literal phrase in the subject. A domain excludes its subdomains. There are no wildcard rules. Phrases use normalized case and spacing. The first matching rule gets the count.

```json
[
  {"domain": "reservations.example.invalid", "subject": "hotel booking"},
  {"domain": "tickets.example.invalid", "subject": "train reservation"}
]
```

Run the preview first. It reads matching messages locally and reports counts in rule order. Omit `--dry-run` to save the plans.

```sh
crumbs import-msgvault data/msgvault/msgvault.db exports/booking-rules.json --dry-run
crumbs import-msgvault data/msgvault/msgvault.db exports/booking-rules.json
crumbs imports msgvault
crumbs itinerary
```

The reader opens the msgvault SQLite file read-only and does not launch a daemon, contact a provider or use a model. It checks incoming email metadata before reading any matched MIME payload. It excludes messages marked as from you, authored drafts, forwards and deletions. A sender domain in an archive does not authenticate a sender.

- The reader looks for JSON-LD scripts in the main HTML body with an explicit Schema.org context, including lists and `@graph` entries. It accepts [lodging](https://schema.org/LodgingReservation), [flights](https://schema.org/FlightReservation), [trains](https://schema.org/TrainReservation), [restaurant reservations](https://schema.org/FoodEstablishmentReservation) and [event tickets](https://schema.org/EventReservation). It also recognizes [older hotel date fields](https://developers.google.com/workspace/gmail/markup/reference/hotel-reservation).
- `no_markup` counts matches without supported markup. The reader ignores attachments, text-only mail, HTML microdata, quoted blocks and remote resources. It does not execute scripts. `unreadable` includes invalid messages, unsupported encryption or compression, missing sent times with offsets and payloads larger than 4 MiB before or after decompression. A malformed block can exclude a whole message. These counts can include real reservations.
- The owner’s itinerary, **History → Plans**, Calendar and overlapping trips show plan dates, status, flight details or short property, station, restaurant or event names. The reported booking status cannot establish attendance. Only timestamps with offsets get UTC equivalents. Names can still be sensitive. Avoid sharing the itinerary.
- The local Crumbs database retains a private numeric message reference, rule position and keyed digests for the vault, rule and plan identity. It does not copy message bodies, addresses, subjects, prices, passengers, attachments or raw reservation numbers into the plan. The original mail stays in msgvault.
- For [train reservations](https://schema.org/TrainTrip), Crumbs saves the departure and arrival stations and a recognizable train number, if present. Reimport the same messages to fill missing rail fields on older plans. The preview reports these separately as `train_backfills`. [Compare saved tickets](itineraries.md#compare-documents) to inspect a possible match.
- A newer sent timestamp can revise or cancel a booking with the same reference, account, sender domain, type, start date and matching route or name. Different dates, changed names, missing references or missing reservation fields can leave separate plans or an unmatched cancellation. Inspect changes in the original messages. A conflict at the same revision time aborts the import. Replays skip identical observations.
- Removing a message from msgvault never removes a Crumbs plan. To withdraw a batch from Crumbs, [preview its removal](pipeline.md#remove-an-import). Removing a cancellation can restore an older version. Reimporting the same selected mail can restore a withdrawn observation.
