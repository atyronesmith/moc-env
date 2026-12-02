# Slack app setup for status reports

**Status:** planned; app setup is documented, publishing is not implemented.

This document records how to create the Slack app that `moc-env` status reports
would publish through. It covers app creation, scopes, installation, the bot
token, verification, token storage, and what other workspace members can see.

The publishing code is not implemented. `moc-env publish slack` exists as a
placeholder that prints a coming-soon message and exits 2. The planned path is
summarized at the end so the app and its scopes can be reviewed against it.

## What kind of app this is

The app is an outbound bot only. It posts messages, uploads report files, and
optionally maintains a channel canvas. It does not listen for events, respond to
slash commands, or run a service anywhere.

The Slack app-creation page offers three entry points. Two reach the same
internal app:

- **Paste a Manifest** is the shortest path and keeps the scope list reviewable
  in one place. Use this one.
- **Pick features** works too: enable the Bots feature and add the same scopes
  by hand.
- **Fetch and follow the instructions at
  <https://docs.slack.dev/agent-setup/prompt.md>** is Slack's agent-setup flow.
  Those instructions tell a coding agent to install the Slack skills plugin and
  scaffold a Bolt starter agent with the Slack CLI, which needs a language
  choice, an AI provider, and a hosted process. Nothing here needs that.

## Prerequisites

- Permission to create and install apps in the workspace. Workspace owners can
  restrict installs, and Enterprise Grid organizations can require admin
  approval or block apps entirely.
- A target channel. A private channel is recommended so the audience matches
  the report audience.
- Permission to invite apps to that channel, or a channel owner who can.

## Create the app from a manifest

Open <https://api.slack.com/apps>, choose **Create New App**, then **From
scratch** or **Paste a Manifest**, select the workspace, and paste this manifest:

```yaml
display_information:
  name: moc-env
  description: Posts repository configuration status reports
  background_color: "#2c2d30"
features:
  bot_user:
    display_name: moc-env
    always_online: false
oauth_config:
  scopes:
    bot:
      - chat:write
      - files:write
      - canvases:write
      - canvases:read
      - channels:read
      - groups:read
settings:
  org_deploy_enabled: false
  socket_mode_enabled: false
  token_rotation_enabled: false
```

Click **Next**, then **Create**. If the workspace rejects the canvas scopes,
remove `canvases:write` and `canvases:read` and create the app again with the
remaining scopes; see [Fallbacks](#fallbacks-when-a-capability-is-unavailable).

| Scope | Needed for | Required |
|---|---|---|
| `chat:write` | Posting the status digest | Yes |
| `files:write` | Uploading the full report as a file | Only with `--file` |
| `canvases:write` | Creating and updating the channel canvas | Only with `--canvas` |
| `canvases:read` | Reading canvas sections back | Optional |
| `channels:read` | Resolving a public channel name to an ID | Optional |
| `groups:read` | Resolving a private channel name to an ID | Optional |

Passing a channel ID such as `C0123456789` avoids the last two scopes.

## Install and collect the bot token

1. In the app's left sidebar, open **Install App** (or **OAuth & Permissions**).
2. Click **Install to Workspace**, then **Allow**.
3. Copy the **Bot User OAuth Token**, which starts with `xoxb-`. This is the
   value used as `SLACK_BOT_TOKEN`.

Adding or removing scopes later does not change the existing grant. Slack shows
a **Reinstall to Workspace** banner on the OAuth page, and reinstalling is
required before the new scopes take effect.

## Invite the app to the channel

In the target channel, run:

```text
/invite @moc-env
```

A bot that is not a member cannot post in that channel or edit its canvas. This
is the most common cause of `not_in_channel` errors from a token that otherwise
works.

## Verify the install

Every Slack Web API response reports the granted scopes in the
`x-oauth-scopes` header, so the token can be checked without changing anything.
Load the token without leaving it in shell history:

```sh
read -r -s SLACK_BOT_TOKEN
export SLACK_BOT_TOKEN
```

Then confirm the identity and scopes:

```sh
curl -sS -D - -o /dev/null \
  -H "Authorization: Bearer $SLACK_BOT_TOKEN" \
  https://slack.com/api/auth.test | rg -i '^x-oauth-scopes:'
```

The response should include `"ok": true` in the body and the expected scopes in
the header. A token missing `chat:write` can authenticate but cannot post.

To confirm the app is a member of the target channel:

```sh
curl -sS -H "Authorization: Bearer $SLACK_BOT_TOKEN" \
  "https://slack.com/api/conversations.info?channel=C0123456789" \
  | rg -o '"is_member":(true|false)'
```

## Canvas availability

`canvases.create` and `canvases.edit` require `canvases:write`. Beyond the
scope, three things affect whether a canvas works:

- A channel has one channel canvas. Calling `canvases.create` with `channel_id`
  returns `already_exists` when one is present, and it does not adopt a canvas
  that a person created by hand. The publisher therefore needs the existing
  canvas ID or its own canvas-state file.
- Plans and workspace or Grid policies can disable canvas creation even when
  the token carries the scope. A scope check cannot detect this.
- `canvases:read` is only relevant if something reads canvas sections back.

The only reliable test is one explicit create against a scratch channel. This
creates a real canvas, so clean it up afterwards:

```sh
curl -sS -X POST https://slack.com/api/canvases.create \
  -H "Authorization: Bearer $SLACK_BOT_TOKEN" \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{"channel_id":"C0123456789","title":"moc-env canvas test","document_content":{"type":"markdown","markdown":"test"}}'
```

## Store the token

Store the token in Bitwarden Secrets Manager under the key `SLACK_BOT_TOKEN` and
resolve it the same way `GITHUB_TOKEN` is resolved today: process environment
first, then a Bitwarden secret UUID from the environment or CLI, then the macOS
Keychain item that stores the UUID, and never a token value on the command line.

The Keychain item holds only the Bitwarden secret UUID, not the token itself.
Do not commit the token in `.env` or any other tracked file.

## Visibility

Creating the app notifies nobody, but an installed app and its output are
visible:

| Artifact | Who sees it |
|---|---|
| The app itself | Every workspace member, in the Apps list and search, once installed |
| Digest messages and uploaded files | Everyone in the channel, including channel history, search, and exports |
| Channel canvas | Every channel member, and members may be able to edit it depending on canvas settings |
| Admin views | Workspace owners and admins; Enterprise Grid also records app activity in audit logs |

There is no way to install an internal app that workspace admins cannot see. The
lever is channel scope: use a private channel with the intended audience, and
invite the app only there. For a trial with no impact on the real workspace, use
a separate sandbox or free workspace.

Status reports name environments, clusters, hosts, repositories, and source
paths, and they are repository configuration reports rather than live cluster
health. In a channel with broader membership than the report audience, post only
the digest and link to the full report somewhere access-controlled.

## Fallbacks when a capability is unavailable

| Missing capability | Still possible |
|---|---|
| `canvases:write` or canvas policy | Digest message plus uploaded report file |
| `files:write` | Digest message with a link to a report hosted elsewhere |
| Both | Digest message only |
| `bookmarks:write` instead of canvases | A channel tab that links to a hosted HTML report |

The legacy `files.upload` method is deprecated. Use
`files.getUploadURLExternal` followed by `files.completeUploadExternal`, which
requires `files:write`.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `invalid_auth` | Token was rotated, mistyped, or belongs to another workspace; reinstall and copy the current bot token |
| `missing_scope` | The scope was added but the app was not reinstalled; reinstall from the OAuth page |
| `not_in_channel` | Invite the app with `/invite @moc-env` in that channel |
| `channel_not_found` | Wrong channel ID, or a private channel the app has not joined |
| `already_exists` from `canvases.create` | The channel canvas already exists; edit it by ID instead of creating another |
| Install blocked or pending approval | A workspace owner or Grid admin must approve the app |
| Scopes listed but canvas calls fail | Canvas creation is disabled by plan or policy; use a fallback |

## Planned publishing path

The app exists to support one outbound command, none of which is implemented yet:

1. `moc-env status <environment> --format json --output <file>` produces the
   machine-readable report that already exists today.
2. A digest renderer turns that report into Block Kit: phase summary, gap count,
   top next actions, and a link to the full report.
3. A publisher posts the digest, optionally uploads the Markdown report, and
   optionally creates or updates the channel canvas.
4. A scheduled GitHub Actions workflow runs both steps, with the GitHub and
   Slack tokens supplied as secrets.

Ordinary `status`, `export`, `validate`, and `plan` commands stay offline and
read-only. Publishing remains a separate, explicit step.

## References

- Slack app dashboard: <https://api.slack.com/apps>
- `auth.test`: <https://api.slack.com/methods/auth.test>
- `chat.postMessage`: <https://api.slack.com/methods/chat.postMessage>
- `files.getUploadURLExternal`: <https://api.slack.com/methods/files.getUploadURLExternal>
- `files.completeUploadExternal`: <https://api.slack.com/methods/files.completeUploadExternal>
- `canvases.create`: <https://api.slack.com/methods/canvases.create>
- `canvases.edit`: <https://api.slack.com/methods/canvases.edit>
- `bookmarks.add`: <https://api.slack.com/methods/bookmarks.add>
- Slack agent-setup prompt: <https://docs.slack.dev/agent-setup/prompt.md>
