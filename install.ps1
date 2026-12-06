param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$projectRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
& $Python -m pip install -r (Join-Path $projectRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
$pythonPath = (& $Python -c 'import sys; print(sys.executable)').Trim()
& codex mcp add sequencing-results -- $pythonPath -u (Join-Path $projectRoot 'server.py')
if ($LASTEXITCODE -ne 0) { throw 'MCP registration failed' }
Write-Output 'MCP registered. Authenticate locally before the first query.'
