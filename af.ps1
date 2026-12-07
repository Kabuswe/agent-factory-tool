$ErrorActionPreference = 'Stop'
if (Get-Command py -ErrorAction SilentlyContinue) {
	& py -3.11 "$PSScriptRoot\af.py" @args
} else {
	& python "$PSScriptRoot\af.py" @args
}
exit $LASTEXITCODE
