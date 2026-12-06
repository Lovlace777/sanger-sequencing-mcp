param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
& $Python -u (Join-Path $PSScriptRoot 'server.py')
