# Client Request Alerts

Posts to Slack when a client asks for something in the hub, so the whole team sees it.

| What the client does | Where it comes from | Message |
| --- | --- | --- |
| Turns a site on or off, adds a property, marks one coming soon, asks for photos | Property Listings (`listingPortals/*/changes`) | One message per client, about a minute after their last click |
| Files a website request, or answers a question on one | Website Tickets (`ticketPortals/*/tickets`) | One message per request; answers go in its thread |

When someone at Anomaly marks a listing request done in the hub, a reply goes under the original message.

**Private properties are never posted.** `listingPrivate` is for the owners only. This job does not read it.

- Runs on the studio Mac (the M3): `zsh request-alerts/install.sh`. If that Mac is off, messages go out when it is back.
- The channel is set in the hub: gear, Connections, Client requests. It must be a public channel, or the Slack app must be invited to it.
- Slack goes through the Shared Connection (`shared-connection/README.md`). No keys live here.
- Tests: `/usr/bin/python3 request-alerts/test_alerts.py`

**Adding another kind of request:** write one method like `tickets` and add it to the list in `look`.
