---
name: scheduled-tasks-no-focus-steal
description: >
  Stop a scheduled or recurring background job putting a terminal window on the screen and
  stealing focus. Use when a window keeps popping up, a terminal flashes every few minutes, or a
  script "takes over the screen", and use it BEFORE registering any new recurring task on
  Windows, macOS or Linux so the job is born silent. Covers Task Scheduler principals and
  session 0, launchd agents and daemons, systemd user units, how to prove which session a job
  ran in, and the measurement traps that make this look fixed when it is not.
---

# Scheduled jobs must not take the screen

A job that draws a window every five minutes takes keyboard focus mid-sentence.

> **On Windows, a scheduled task is interactive because of its PRINCIPAL, not its arguments.**

Every "hide the window" switch is a property of a process *inside* a logon session. The
principal decides which session the process is created in at all. In the interactive session
you are arguing with a window that already exists; in session 0 there is no desktop to draw on.

So move the job out of the interactive session. Do not reach for a window-style flag, a VBS
wrapper or the "Hidden" checkbox first.

## Windows: Task Scheduler

| principal `LogonType` | runs in | draws on your screen | use for |
|:--|:--|:--|:--|
| `Interactive` (XML: `InteractiveToken`) | your desktop session | **yes** | a job that must itself appear on the desktop |
| `S4U` | session 0 | no | **default for jobs that read state or drive other processes** |
| `Password` | session 0 | no | when the job needs network credentials; stores a password |
| `ServiceAccount` | session 0 | no | SYSTEM-level work |

`S4U` ("run whether the user is logged on or not", "do not store password") stores no
password. The limits: it has no network credentials (authenticated file shares fail) and no
access to files encrypted for the user. The account needs the *Log on as a batch job* right,
and registering the task may need an elevated shell.

Registration commands, conversion of an existing task and the traps are in
[references/windows-task-scheduler.md](references/windows-task-scheduler.md).

A useful pattern: **a silent S4U supervisor that triggers an interactive task** when a worker
really does need the desktop. The watchdog does not need a desktop; the thing it restarts does.

## macOS: launchd

A LaunchAgent running a shell script gets no Terminal window. If something flashes or takes
focus, it is the *program* activating: `open -a`, `osascript ... activate`, or launching an
`.app`. Use `open -g` to open without bringing forward, and remove `activate` calls.

Choose the domain on purpose: a LaunchAgent runs inside your login session (it can reach the
desktop), a LaunchDaemon runs in the system context with no desktop, as root unless
`UserName` is set.

`~/Library/LaunchAgents/io.github.alex-foster-personal.agent-skills-af.example.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>io.github.alex-foster-personal.agent-skills-af.example</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>date >> /tmp/agent-skills-example.log</string>
  </array>
  <key>StartInterval</key>
  <integer>300</integer>
  <key>ProcessType</key>
  <string>Background</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.alex-foster-personal.agent-skills-af.example.plist
launchctl bootout gui/$(id -u)/io.github.alex-foster-personal.agent-skills-af.example   # remove
```

## Linux: systemd

A `systemd --user` service has no controlling terminal. If a window appears, something in the
unit is starting a GUI client against `DISPLAY` or `WAYLAND_DISPLAY`, which the user manager
may have inherited from the desktop. Unset them in the unit.

```ini
# ~/.config/systemd/user/example.service
[Service]
Type=oneshot
UnsetEnvironment=DISPLAY WAYLAND_DISPLAY
ExecStart=/bin/sh -c 'date >> /tmp/agent-skills-example.log'
```

```ini
# ~/.config/systemd/user/example.timer
[Timer]
OnBootSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
```

`systemctl --user daemon-reload && systemctl --user enable --now example.timer`. Cron is the
other silent option; it has no display unless the job sets one.

## Prove it, and do not fool yourself

**On Windows, measure the session id, not the window.**

```powershell
Get-Process -Name powershell,pwsh,cmd,conhost,wscript -ErrorAction SilentlyContinue |
  Select-Object Name, Id, SessionId, StartTime
```

Session 0 is invisible. Your interactive session is the one `explorer.exe` is in. Sample
across a full tick of the schedule and compare new process ids.

- **Counting `conhost` processes is noise.** Remote logins spawn their own. Attribute by
  process id and session, never by count.
- **Window enumeration from another session is blind.** A probe in session 0 cannot see
  windows on your desktop, and reports "no window" without any error. Run a positive control
  (a window you know is visible); if the instrument cannot see that, its negatives mean nothing.

## Also ask: why is it running that often?

**A watchdog must stand down when the thing it watches cannot possibly be healthy.** A client
watchdog that restarts its client while the server is off will relaunch on every tick. Probe
the dependency first, log state changes only, and rotate the log.

## Checklist for any new recurring job

- [ ] Principal is `S4U` (Windows), a plain script agent (macOS) or a user unit (Linux)
- [ ] It stands down instead of flapping when its dependency is absent
- [ ] It logs state changes, not every tick, and the log rotates
- [ ] The registration was read back, and the job's output has a fresh timestamp
- [ ] Any probe task or file used to diagnose it has been removed
