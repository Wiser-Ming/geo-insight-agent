param(
    [ValidateRange(1, 65535)][int]$Port = 8768,
    [string]$Project = "geo-case",
    [string]$DataDir = "$PSScriptRoot\data\local",
    [string]$BrowserProfileRoot,
    [string]$KnowledgeHome,
    [string]$KnowledgePython,
    [ValidateSet('system', 'public_doh')][string]$PublicDnsMode = 'system',
    [ValidateRange(0, 999999999)][int]$ModelCostMicros,
    [switch]$RequireAccessToken
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:GEO_PUBLIC_DNS_MODE = $PublicDnsMode
if (-not $RequireAccessToken) {
    [Environment]::SetEnvironmentVariable("GEO_INSIGHT_WORKBENCH_TOKEN", $null, "Process")
} elseif (-not $env:GEO_INSIGHT_WORKBENCH_TOKEN) {
    throw "GEO_INSIGHT_WORKBENCH_TOKEN is required when RequireAccessToken is selected."
}

foreach ($name in "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL") {
    if (-not [Environment]::GetEnvironmentVariable($name, "Process")) {
        $value = [Environment]::GetEnvironmentVariable($name, "User")
        if ($value) { [Environment]::SetEnvironmentVariable($name, $value, "Process") }
    }
}
if (-not $env:GEO_COLLECTION_BROWSER_CONFIG) {
    $config = Join-Path $DataDir "geo-live-browser.json"
    if (Test-Path -LiteralPath $config) { $env:GEO_COLLECTION_BROWSER_CONFIG = (Resolve-Path -LiteralPath $config).Path }
}
if ($BrowserProfileRoot) {
    $env:GEO_COLLECTION_PROFILE_ROOT = (Resolve-Path -LiteralPath $BrowserProfileRoot).Path
}
if (-not $KnowledgeHome) {
    $localKnowledge = Join-Path $PSScriptRoot 'knowledge_base'
    if (Test-Path -LiteralPath $localKnowledge) { $KnowledgeHome = $localKnowledge }
    else {
        $commonGitDirectory = [string](git rev-parse --path-format=absolute --git-common-dir)
        $commonKnowledge = Join-Path (Split-Path -Parent $commonGitDirectory.Trim()) 'knowledge_base'
        if (Test-Path -LiteralPath $commonKnowledge) { $KnowledgeHome = $commonKnowledge }
    }
}
if ($KnowledgeHome) {
    $env:GEO_KNOWLEDGE_HOME = (Resolve-Path -LiteralPath $KnowledgeHome).Path
    if (-not $KnowledgePython) {
        $KnowledgePython = Join-Path (Split-Path -Parent $env:GEO_KNOWLEDGE_HOME) '.venv-kb\Scripts\python.exe'
    }
    $env:GEO_KNOWLEDGE_PYTHON = (Resolve-Path -LiteralPath $KnowledgePython).Path
}
if ($ModelCostMicros -gt 0) {
    $env:GEO_LIVE_MODEL_PROJECT = $Project
    $env:GEO_LIVE_MODEL_COST_MICROS = [string]$ModelCostMicros
}
if (-not (Test-Path -LiteralPath (Join-Path $DataDir "business.sqlite3"))) {
    uv run --locked geo-insight init --project $Project --data-dir $DataDir
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
Write-Host "GEO Insight Agent   http://127.0.0.1:$Port/"
uv run --locked geo-insight serve --project $Project --port $Port --data-dir $DataDir
exit $LASTEXITCODE
