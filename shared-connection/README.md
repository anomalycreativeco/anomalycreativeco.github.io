# Shared Connection

One Slack connection and one Frame.io sign-in for every Studio Hub app. An app never stores a
Slack token, a Slack webhook, an Adobe client secret or a Frame.io token. It sends a **studio key**
and asks the shared connection to post to Slack or to call Frame.io for it.

- Service: `https://anomaly-frameio-bridge.weathered-bird-9848.workers.dev` (a Cloudflare Worker;
  source in the separate `Anomaly-Frameio-Bridge` repo, deployed by Daniel by paste).
- Interface version: **1.0**. Additions will not break what is written here.
- Frame.io calls run as the studio account. Uploads show in Frame.io under that account, so put
  the editor's name in your Slack note or hub card if it matters.
- Nothing can be deleted through the shared connection.

## Proving you are an Anomaly app

Send one of these on every request:

| Caller | Header |
| --- | --- |
| An app on a Mac (Python, a background job) | `X-Studio-Key: <this Mac's studio key>` |
| A hub web page with a signed-in person | `Authorization: Bearer <Firebase ID token>` (staff only: owners, the studio domain, managers and admins) |

Also send `X-Studio-App: your-app-name` (letters, digits, dashes).

**Where the studio key comes from.** It lives in the Mac's Keychain: service
`anomaly-studio-hub.connect`, account `studio_key`. Never put it in a file, a log or the repo.

- The always-on studio Mac already has one. A job that runs there just reads the Keychain.
- An editor's Mac gets its own key automatically: the app's page, opened inside the Studio Hub,
  receives the signed-in person's ID token from the hub and calls `POST /connect/enroll`; the
  answer holds a new key for that Mac, which the app saves to the Keychain. No one types anything.
  Daniel can list and revoke Macs in the hub (gear, Settings, Connections).

## Python: use the client

`shared-connection/studio_connect.py` is one file with no dependencies. Copy it next to your app
or import it from the hub repo.

```python
import studio_connect as sc
sc.APP = "captioning-bot"

sc.slack_post("Captions are ready: Moriarty, 3 videos")           # the studio channel
sc.slack_post("Carousel is up", channel="#client-moriarty")       # a specific channel

acc = sc.account_id()                                             # the studio's Frame.io account
kids = sc.fio_list("/accounts/%s/folders/%s/children?page_size=100" % (acc, folder_id))
sc.fio_download(acc, file_id, "/path/in.mp4")                     # straight from Frame.io storage
made = sc.fio_upload(acc, folder_id, "/path/out.mp4")             # straight to Frame.io storage
```

Errors raise `sc.ConnectError` with a message written for a person; show it as it is.
`/usr/bin/python3 studio_connect.py status` prints whether Slack and Frame.io are connected.

## Slack

`POST /slack/post`

```json
{ "text": "Required. Also the notification preview when blocks are sent.",
  "blocks": [],
  "channel": "#optional-other-channel",
  "thread_ts": "optional, to reply in a thread" }
```

- Leave `channel` out to post to **the studio channel**. That channel is one setting, changed by
  Daniel in the hub (gear, Settings, Connections). Never hard-code its name in an app, and never
  show a channel name in your app's own wording; say "the studio Slack channel".
- `channel` may be `#name` or a Slack channel id. The Slack app can post to any public channel; a
  private channel needs the app invited.
- Success: `200 {"ok": true, "channel": "<id>", "ts": "<message ts>", "posted_to": "#name"}`.
- Failure: `{"ok": false, "error": "<slack code>", "message": "<plain words>"}` with status 502
  (Slack refused), 503 (Slack not connected yet) or 400 (bad request). A Slack failure should
  never fail your job: log `message` and carry on.
- The message is posted under your app's name, taken from `X-Studio-App` (`captioning-bot` shows
  as "Captioning Bot"). Add `"as": "Some Name"` to the body to choose the name for one message.
  The answer includes `posted_as`.
- Text only. File uploads to Slack are not part of 1.0.

## Frame.io

`<METHOD> /fio/<Frame.io V4 path>` is the Frame.io V4 API with the same paths, queries, request
bodies and answers. Example: `GET /fio/accounts/<acc>/folders/<id>/children?page_size=100`.
Frame.io's `links.next` values (`/v4/...`) can be sent back as `/fio/v4/...` unchanged.

Allowed:

- **GET**: `/me`, `/accounts`, and anything under `/accounts/<studio account>/` (workspaces,
  projects, folders, children, files with `?include=media_links.original`, comments, metadata).
- **POST** `/accounts/<acc>/folders/<id>/folders` (make a folder)
- **POST** `/accounts/<acc>/folders/<id>/files/local_upload` and `.../remote_upload`
- **POST** `/accounts/<acc>/folders/<id>/version_stacks`
- **POST** `/accounts/<acc>/files/<id>/comments`, **PATCH** `/accounts/<acc>/comments/<id>`
- **POST** `/accounts/<acc>/projects/<id>/shares`, **POST** `/accounts/<acc>/shares/<id>/assets`,
  **PATCH** `/accounts/<acc>/shares/<id>`
- **PATCH** `/accounts/<acc>/(files|folders|version_stacks)/<id>` and `.../<id>/move`,
  **POST** `.../<id>/copy`
- **PATCH** `/accounts/<acc>/projects/<id>/metadata/values` (the Status pill and other fields)

Anything else answers `403` with a sentence saying so. `DELETE` is never allowed. Need another
call? Ask for it to be added to the allow-list rather than working around it.

**Uploading a file.** `POST .../files/local_upload` with `{"data": {"name", "file_size"}}`.
The answer's `data.upload_urls` is a list of `{url, size}`. `PUT` each part of the file, in order,
straight to its `url` with headers `x-amz-acl: private` and `Content-Type: <data.media_type>`.
The file's bytes never go through the shared connection (request bodies over 512 KB are refused).

**Downloading a file.** `GET .../files/<id>?include=media_links.original`, then fetch
`data.media_links.original.download_url` directly. Send a browser-like `User-Agent`; Frame.io's
file servers refuse Python's default.

**Rate limits.** A Frame.io `429` is passed through with its `Retry-After` header. Wait and retry.

**The sign-in.** The service keeps the studio's Adobe sign-in alive by itself (it renews on use
and once a day). If it ever lapses, calls answer `502` with a sentence that says Daniel needs to
renew it on the studio Mac; show that sentence.

## Status and settings

- `GET /connect/status` → `{"version", "slack": {"ok", "bot", "team"}, "frameio": {"ok", "user",
  "renewedAt"}, "settings": {"slack_channel"}, "you": {"kind", "who", "owner"}}`. Use it for a
  "Test connection" button.
- `GET /connect/settings` → `{"slack_channel": "#..."}`. Read-only for apps.
- `POST /connect/enroll` (Firebase ID token only) `{"mac": "Sam's MacBook", "app": "mls-studio"}`
  → `{"ok": true, "key": "<save to Keychain, shown once>"}`.
- `POST /connect/settings`, `GET|POST /connect/keys`: owners, from the hub's Settings window.

## Rules for apps

1. No Slack or Frame.io secret in the app, its settings page, its Keychain items or its docs.
2. No Slack channel name in the app's wording or config. One exception: a per-client channel
   chosen by a person in the hub.
3. The studio key goes to the Keychain only. Never log it, print it or write it to Firestore.
4. A Slack failure is a warning, not a failed job.
