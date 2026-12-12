# Connecting a Muse agent to Crumbs (owner steps)

The Muse agent reaches one port through your private tunnel with a read-only token. The database stays local. That token allows requests for private text, approximate locations, evidence and photo previews.

## 1. Pick the tunnel

Use your tailnet (Tailscale or Headscale). Do not open a public port.

- Join the Crumbs machine and the Muse agent's VM to the same tailnet.
- Add an ACL that lets only the Muse VM reach the Crumbs machine on TCP 8770.
- Use the Crumbs machine's MagicDNS name, not its IP, everywhere: the IP can change when a
  device rejoins, and Muse approves each exact address form separately.

## 2. Create two tokens

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # run twice
```

- `CRUMBS_API_TOKEN`: the owner token (PWA, phone location updates, review answers).
- `CRUMBS_AGENT_TOKEN`: the Muse token. It is read-only and capped at privacy tier 1
  (coordinates rounded to about 1 km, file names stripped).

Set both variables in the server environment. If stored in an ignored `.env`, use a trusted launcher that loads them. The API does not load these tokens from a file. Keep credentials out of shell history and git.

The agent can read named places, approximate locations, evidence cards and stripped photo previews. Image pixels and text may still identify people or places. Treat this as access to private records. At tiers 0 and 1, nearby and anchor searches round both the search center and stored positions to two decimal places before comparing distances. Ask applies the same rule to nearby visits at tier 1. This can change which visits fall inside a radius. Searches of photo file names require owner access at tier 2. Tier 0 gives counts on search, visits, places, nearby and anchor routes. Detail routes reject tier 0.

At tier 1, `/v1/visit/{id}` shows candidate names, kinds and evidence, plus the time relationship of nearby GPS dwells. Stored distances from a photo stop to a venue or dwell and the dwell IDs require owner tier 2. The same restriction applies to candidate distances in `/v1/anchor`. Approximate search distances are still available.

## 3. Run Crumbs on the tailnet address

```bash
crumbs serve --host <tailnet IP of this machine>
```

This can run alongside a token-free `crumbs serve` on 127.0.0.1 for the local PWA: the two
bind different addresses and read the same database.

If the agent platform injects credentials only on HTTPS requests, put Tailscale Serve in front.
The API logs authentication failures without request paths, client addresses or authorization headers. It stays tailnet-only, with a valid certificate:

```bash
sudo tailscale serve --bg --https=8443 http://<tailnet IP of this machine>:8770
```

The base URL is then `https://<MagicDNS name>:8443`. Pick a free Serve port (443, 8443, or 10000);
`tailscale serve status` shows routes already in use.

A non-loopback bind refuses to start without `CRUMBS_API_TOKEN`. Use distinct owner and agent tokens.
Agent Ask uses the [configured general model](../model-endpoints.md), with an optional vision tool.
The default Glimmer endpoint is `http://127.0.0.1:18080`. Basic search uses the local database.

## 4. Configure the Muse agent

- The base URL (`https://<MagicDNS name>:8443` behind Serve, or `http://<MagicDNS name>:8770` directly) goes in the agent's plain configuration.
- Enter `CRUMBS_AGENT_TOKEN` through the agent platform's secure credential form, registered to
  that one host as a Bearer header. On Muse a helper sends a placeholder that is swapped for the
  real token only on requests to that host, so the token never appears in commands or chat.
- Give it [crumbs-skill.md](../../crumbs/skills/crumbs-skill.md) as a persisted skill (Muse repackages the
  "how to call" parts as helper commands).
- Set its HTTP timeout to at least 120 s: agent answers take 30 to 90 s.

## 5. Check it

From the Muse side, through its helper:

1. An unauthenticated `GET /v1/health` returns `{"status": "ok"}` on a protected server.
2. One harmless authenticated call, e.g. `GET /v1/places?q=cafe`: this proves the credential
   swap works through the tunnel.
3. Chat tests: a known question ("where did I have soup dumplings in Taipei?"), an unknown one
   ("have I been to Paris?"), and an offline case (stop the server: the agent must say Crumbs is
   offline, not guess).

The [read-only contract](openapi.json) is available without a token at `GET /v1/openapi.json`.

With the agent token, `GET /v1/ask` returns up to ten result cards. Crumbs filters the response to the published fields, including inside dishes and place records. Review controls, rejected labels, raw check-in details, internal evidence lists and tool traces stay out of the structured response. The text and card titles can still name private places, including places supported by check-ins.
The server generates it from the registered read routes. No owner write actions or owner-only reports appear there.

## What crosses the line

| Stays on your box | Goes to the Muse agent |
|---|---|
| Photos, EXIF/GPS, location history, the database, local model inference | The question, the answer text, the evidence cards (dates, read text, dish names, record ids), and photo previews only if the agent asks for one |

Enabling a [remote model](../model-endpoints.md) also sends that model its inputs, which can include evidence, questions and photos. This is separate from access granted to the agent.
