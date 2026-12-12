# Deploy Mini from Pro

Run from the Pro checkout with Python 3.9+ and an existing SSH connection to Mini:

```sh
python3 ops/deploy_mini.py 82ac78b --check
python3 ops/deploy_mini.py 82ac78b
```

The first command validates only. The second deploys and requests one Backend
restart. Run when no order submission is in flight. Neither command sends broker
writes or changes Gateway. This updates Backend and served web files, not the
installed iPhone app. Health means HTTP process health, not broker connectivity,
account correctness or chart acceptance.

## One-time local settings

Create `ops/deploy-mini.local.json` on Pro (Git ignores this file):

```json
{
  "host": "your-mini-ssh-alias",
  "identity": "~/.ssh/your-mini-key",
  "repo": "~/Projects/AllYouNeedIsWheel",
  "branch": "main"
}
```

`identity` is optional when your SSH configuration supplies it. Values can be
overridden with `--host`, `--identity`, `--repo`, and `--branch`. Do not commit
machine addresses, keys, credentials or local configuration. The Mini user must
already have `python3`, Git and the configured Backend LaunchAgent.

## What happens

1. Stop if Pro or Mini has staged, unstaged or untracked files, an unfinished Git
   operation, an unexpected origin, or Mini is not on the selected branch.
   Ignored settings, logs and databases are preserved.
2. Fetch the selected branch from the fixed GitHub repository on Pro. Resolve the
   requested short/full SHA and verify that it belongs to that branch. Mini must
   be an ancestor of the target; divergence and downgrades stop without reset.
3. Verify Mini's existing Backend process and health. `--check` ends here.
   If Mini already has the target SHA and is healthy, deployment is a no-op.
4. Transfer an incremental Git bundle over SSH; Mini does not need GitHub access.
   Acquire the existing Backend restart lock, repeat preflight, and reject a
   changed Mini HEAD. Create `rollback/deploy-<timestamp>-<id>` at the old SHA.
5. Record the pending deployment in `.git/wheel-deploy-pending.json`, fast-forward
   to the exact target without overwriting ignored files, and send SIGTERM only
   to `com.wahbun.allyouneediswheel`. The existing KeepAlive policy restarts it.
6. Wait up to 90 seconds for a different Backend PID and healthy HTTP response.
   Recheck target SHA and clean workspace, then remove the pending record and
   report success. Network calls have separate bounded timeouts.

The script does not install dependencies, migrate databases, change service
configuration, force-reset Git, or automatically roll back. Commits requiring
those steps need separate preparation. Refresh the browser after deployment.

## Failure or interrupted connection

Stop and inspect Mini before rerunning. A failure after update begins can mean
the new code is present but the running version is unknown. The pending record
blocks another deployment until the operator reconciles the state. The printed
rollback branch and the pending record retain the previous SHA; no record is
removed automatically on failure.

On Mini, inspect:

```sh
cd ~/Projects/AllYouNeedIsWheel
git status --short
git rev-parse HEAD
cat .git/wheel-deploy-pending.json
launchctl print "gui/$(id -u)/com.wahbun.allyouneediswheel"
curl --max-time 10 -fsS http://127.0.0.1:8000/health
tail -n 60 logs/web-error.log
```

If necessary, use the recorded rollback branch in a separately reviewed recovery;
the deploy command deliberately refuses backward updates. Do not delete the
pending record merely to bypass a failure. Clear it only after confirming the
intended checkout, Backend process and health (including any manually completed
restart). A deployment rollback preserves code, not a snapshot of live databases.

## Validation

`python3 tests/test_deploy_mini.py` uses disposable real Git repositories and
mocked Backend calls. It never connects to SSH or IB. REA inspected the actual
Mini LaunchAgent before implementation: fixed service label, project working
directory, KeepAlive enabled, one Gunicorn worker. Evidence:
`ev_4dcdb4b4b687abf82cdd8f3ec3268c33185ff5299587268dd8626a743f02f150`.

## Use from iPhone or Mac Shortcuts

The private **Wheel Backend** shortcut offers deployment and restart-only branches.
See [shortcut setup](BACKEND_SHORTCUT.md). This route performs the GitHub fetch on
Mini and does not require Pro to be awake. It checks Mini's worktree; the Pro CLI
checks both worktrees. Neither route commits unreviewed local changes.

## Dual Gateway weekly login

The managed dual Gateway uses New York time. It keeps the daily 23:45
auto-restart and schedules an IBC cold restart on Sundays at 07:30 for each
session (19:30 in Beijing during US daylight time, 20:30 in winter).
Live still requires the account holder to approve IB Key. A timed-out
challenge is not automatically retried.

Deploying the repository does not change the environment of a running
container. Apply the updated dual Compose configuration during an authorized
Gateway maintenance window. A plain Docker restart retains the old environment.
After the container is recreated, verify just the three settings below in
each generated IBC configuration (do not print the complete files).

```sh
docker exec wheel-gateway-dual bash -c 'for mode in live paper; do
  echo "$mode"
  grep -E "^(ColdRestartTime|AutoRestartTime|ReloginAfterSecondFactorAuthenticationTimeout)=" "${IBC_INI}_$mode"
done'
```

Expect `07:30`, `11:45 PM` and `no` for the respective settings.
The session watchdog reports `gateway_dialog_open` when the same verified
Gateway JVM has an extra visible Gateway window. It cannot tell what the
dialog says. Inspect that session before taking action. `waiting_for_login`
does not establish that a notification was delivered to a phone.

## Historical data recovery

The existing session watchdog checks each Gateway independently on NYSE trading
dates in New York, including premarket, outside scheduled maintenance. An
inactive historical data farm (IB message 2107) can be idle while healthy.
When this warning appears without a connected US history farm, or IB explicitly
reports a US historical farm disconnect (2105), the watchdog requests the last 30 regular-session minutes of QQQ from the previous trading
date. No chart subscription or order is opened. A valid bar clears the incident.
A rejection, missing entitlement or empty reply does not qualify as a timeout.

Repeated eight-second timeouts on the same authenticated session must span at
least one minute. The watchdog then verifies the current container, process,
login and window state again and checks Wheel for unresolved order changes.
It asks the affected session's IBC wrapper to restart only that Gateway.
The peer and the shared container stay running. Reauthentication may require
IB Key. The watchdog records the attempt before dispatch, makes no second
history restart for this incident, and requires a successful history response
to rearm. Both history rules read the same per-session restart time in `sessions.json`.
Even after a successful probe, the passive Paper history rule and the active historical-data probe
rule must both wait 30 minutes after the last Paper attempt. A Live attempt does
not start or extend the Paper cooldown.

Use **Deploy only** for this change. The installed watchdog reloads its updated
files automatically. Its existing `--check-only` mode reports historical probe
results without requesting a restart.

## Live connectivity and the legacy relay

A confirmed Live API outage can only request a Live recovery. The watchdog
requires a healthy Paper peer, a single identified Live JVM and a completed
login. After checking the current process again and checking for unresolved
local order changes, it asks the Live IBC wrapper to restart its own JVM.
If the native Live forwarding process and its listener have both disappeared,
it starts only the native Live forwarder instead. A missing or ambiguous JVM
requires manual investigation. This path never restarts the shared container.

The old Mini LaunchAgent `com.wahbun.wheel.paper-relay` targets the retired
`ib-gateway` container. Leave it disabled on a dual-session installation.
Its original plist can be retained for rollback. The current Paper forwarder
runs inside the dual container. The Docker Desktop health check and native
Gateway maintenance schedules are separate from these per-session rules.
