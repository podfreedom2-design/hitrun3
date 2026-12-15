# Registers the daily 08:00 (PC local time = Asia/Bangkok) Telegram signal task. Safe to re-run (replaces the task).
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$bat = Join-Path $dir 'DAILY0800.bat'
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument ('/c ""' + $bat + '""') -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Daily -At '08:00'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'HitrunP3_Daily0800' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'HitRun P3: refresh data, compute signal from holdings.json, send to Telegram, log to results\notify_log.txt' -Force | Out-Null
Get-ScheduledTask -TaskName 'HitrunP3_Daily0800' | Select TaskName,State | Format-Table -AutoSize