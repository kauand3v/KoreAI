# Slack app for KoreAI

The Slack integration lives in the backend (`backend/app/integrations/slack/`).
This folder holds the Slack app definition (`manifest.json`) and the setup
steps.

What the app does:

| Feature | Setting | What happens |
| --- | --- | --- |
| Slack tools | `SLACK_BOT_TOKEN`, `SLACK_ALLOWED_CHANNELS`, `TOOLS_ENABLED`, a grant in the tools file | Agents granted `slack.post_message` or `slack.read_messages` can post to / read the allowed channels. Posting needs a human approval by default. |
| Mentions start runs | `SLACK_EVENTS_ENABLED=true` (+ token, signing secret, allowed channels) | `@KoreAI <objective>` in an allowed channel starts a run; the result is posted in the thread. |
| Approval buttons | `SLACK_APPROVALS_CHANNEL`, `SLACK_APPROVER_IDS` (+ token, signing secret, `TOOLS_ENABLED`) | Every approval request is posted with Approve / Reject buttons; only the listed users can press them. |

All of it needs the runs API (`RUNS_API_ENABLED=true`).

## Set up

1. Create the app at <https://api.slack.com/apps> → **Create New App** →
   **From an app manifest**, and paste `manifest.json`. Replace
   `https://koreai.example.com` with the public HTTPS URL of your backend
   first (in development, a tunnel to `localhost:8000`). Remove what you do
   not use: `event_subscriptions` if you do not want mentions,
   `interactivity` if you do not want approval buttons, `groups:history` if
   the app never reads private channels.
2. **Install to Workspace**, then copy the **Bot User OAuth Token**
   (`xoxb-...`) to `SLACK_BOT_TOKEN` and, from **Basic Information**, the
   **Signing Secret** to `SLACK_SIGNING_SECRET`.
3. Invite the app to each channel it should use (`/invite @KoreAI`) and list
   their ids in `SLACK_ALLOWED_CHANNELS` (channel details → bottom of the
   **About** tab), optionally with a name the agents will see:
   `C0123ABCD:sales,C0456EFGH:support`.
4. For approval buttons, set `SLACK_APPROVALS_CHANNEL` to a channel the app
   is in and `SLACK_APPROVER_IDS` to the member ids of the people who may
   decide (profile → **⋮** → **Copy member ID**).
5. Grant Slack tools to agents in the tools file, for example
   `"permissions": {"creative": ["slack.post_message"]}`.

When Slack verifies the events URL, the backend must already be running
with `SLACK_EVENTS_ENABLED=true`: it answers Slack's challenge only after
checking the signature.

## Security notes

- Every request from Slack is checked against the signing secret and must
  be less than five minutes old; anything else is refused with `401`.
- The app only acts in `SLACK_ALLOWED_CHANNELS`. Anyone who can mention the
  app in one of those channels can start a run (and spend LLM tokens): pick
  the channels accordingly, especially Slack Connect channels shared with
  other organisations.
- Text posted by agents is escaped, so it cannot ping `@channel` or hide
  links, and link previews are off.
- Messages read from Slack are untrusted text; agents are told not to follow
  instructions found in tool results, and the Guardian checks them for
  credentials.
- The workspace belongs to one tenant, `SLACK_TENANT_ID`: runs started from
  Slack work for it, the Slack tools serve only its runs, and only its
  approval requests are posted to and decided in Slack. With
  `AUTH_MODE=api_keys` it is required for mentions and approval buttons.
  Without it, runs have no tenant. Slack users are not mapped to API keys or
  roles; every decision is in the audit log as `slack:<user id>`.
