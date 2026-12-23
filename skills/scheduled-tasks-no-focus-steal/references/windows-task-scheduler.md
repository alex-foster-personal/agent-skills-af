# Windows Task Scheduler: detail

## Register a new task silently

```powershell
$name    = "io.github.alex-foster-personal.agent-skills-af.example"
$script  = "C:\path\to\job.ps1"
$action  = New-ScheduledTaskAction -Execute "powershell.exe" `
             -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
             -RepetitionInterval (New-TimeSpan -Minutes 5) `
             -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal
```

Remove it with `Unregister-ScheduledTask -TaskName $name -Confirm:$false`.

- `-ExecutionTimeLimit ([TimeSpan]::Zero)` matters for long-running jobs: the default limit is
  72 hours, after which Windows stops the process.
- `[TimeSpan]::MaxValue` as a repetition duration is rejected ("out of range"). Use a large
  valid duration such as 10 years.

## Convert an existing noisy task

```powershell
$task = Get-ScheduledTask -TaskName $name
$principal = New-ScheduledTaskPrincipal -UserId $task.Principal.UserId -LogonType S4U `
               -RunLevel $task.Principal.RunLevel
Set-ScheduledTask -TaskName $name -TaskPath $task.TaskPath -Principal $principal
```

Reuse the task's own `Principal.UserId`. A composed `"$env:USERDOMAIN\$env:USERNAME"` can fail
over ssh with "No mapping between account names and security IDs was done".

## Verify it stuck

```powershell
(Get-ScheduledTask -TaskName $name).Principal.LogonType   # must be S4U
```

Then confirm the job still works: check that what it produces has a fresh timestamp.
`LastTaskResult` 267009 (`0x00041301`) means "currently running", not a failure.

## Driving PowerShell over ssh

- `powershell -Command -` reads stdin a line at a time, so a multi-line pipeline can print
  nothing. Send `-EncodedCommand` (base64 of UTF-16LE) instead:

  ```bash
  ENC="$(printf '%s' "$PS" | iconv -f UTF-8 -t UTF-16LE | base64 | tr -d '\n')"
  ssh user@host.example.com "powershell -NoProfile -EncodedCommand $ENC"
  ```

- A remote POSIX shell eats backslashes in Windows paths. Quote them or use forward slashes.
  From MSYS or Git Bash, set `MSYS_NO_PATHCONV=1` so `/PID`-style options are not rewritten.
- `2>$null` inside a double-quoted ssh command is read by your local shell first. Use
  `-ErrorAction SilentlyContinue`.
