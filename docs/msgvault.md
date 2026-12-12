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
