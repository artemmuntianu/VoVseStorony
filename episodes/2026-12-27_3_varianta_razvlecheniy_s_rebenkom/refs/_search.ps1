# Batch YouTube search via yt-dlp for the episode reference research (ASCII-only script; queries in _queries.txt as UTF-8).
$ErrorActionPreference = 'Continue'
$dir = $PSScriptRoot
$env:PYTHONUTF8 = '1'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$tag = if ($args.Count -gt 0) { $args[0] } else { '' }
$qfile = Join-Path $dir ("_queries$tag.txt")
$log = Join-Path $dir "_search$tag.log"
$outfile = Join-Path $dir ("raw_results$tag.tsv")
$rows = @()
"start $(Get-Date -Format s) qfile=$qfile" | Out-File -LiteralPath $log -Append -Encoding utf8
$queries = Get-Content -LiteralPath $qfile -Encoding UTF8 | Where-Object { $_.Trim() }
$i = 0
foreach ($q in $queries) {
    $i++
    $out = python -m yt_dlp --flat-playlist --no-warnings --print '%(view_count)s|%(duration)s|%(channel)s|%(title)s|%(id)s' "ytsearch25:$q" 2>$null
    foreach ($line in $out) {
        if ($line -match '^\d+\|') { $rows += "$q`t$line" }
    }
    "[$(Get-Date -Format HH:mm:ss)] q$i done: $q ($($rows.Count) rows)" | Out-File -LiteralPath $log -Append -Encoding utf8
}
$rows | Set-Content -LiteralPath $outfile -Encoding utf8
"done rows=$($rows.Count)" | Out-File -LiteralPath $log -Append -Encoding utf8
