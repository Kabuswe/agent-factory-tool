$ErrorActionPreference = 'Stop'

# Scheduled jobs do not have an interactive console. Keep only lifecycle
# metadata here, including a start record if the host dies before Python exits.
if ($args.Count -eq 2 -and $args[0] -eq '-Scheduled' -and $args[1] -in @('run', 'weekly')) {
    $job = $args[1]
    $localRoot = if ($env:AF_HOME) { $env:AF_HOME } else { Join-Path $HOME '.agent-factory' }
    [IO.Directory]::CreateDirectory($localRoot) | Out-Null
    $log = Join-Path $localRoot "scheduled-$job.jsonl"
    function Write-FactoryEvent($phase, $code) {
        $event = @{ ts = [DateTime]::UtcNow.ToString('o'); pid = $PID; phase = $phase; exit_code = $code }
        [IO.File]::AppendAllText($log, (($event | ConvertTo-Json -Compress) + [Environment]::NewLine), [Text.UTF8Encoding]::new($false))
    }
    Write-FactoryEvent 'started' $null
    $code = 1
    try {
        $env:GIT_TERMINAL_PROMPT = '0'
        $env:GH_PROMPT_DISABLED = '1'
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py -3.11 "$PSScriptRoot\af.py" $job --json > $null
        } else {
            & python "$PSScriptRoot\af.py" $job --json > $null
        }
        $code = $LASTEXITCODE
    } finally {
        Write-FactoryEvent 'exited' $code
    }
    exit $code
}

if (Get-Command py -ErrorAction SilentlyContinue) {
	& py -3.11 "$PSScriptRoot\af.py" @args
} else {
	& python "$PSScriptRoot\af.py" @args
}
exit $LASTEXITCODE
