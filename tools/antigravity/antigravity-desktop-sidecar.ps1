param([Parameter(Mandatory = $true)][string]$ConfigPath)

$ErrorActionPreference = 'Stop'
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8

function Quote-ProcessArgument {
    param([string]$Text)
    $escaped = [regex]::Replace($Text, '(\\*)"', {
        param($match)
        $slashes = $match.Groups[1].Value
        return $slashes + $slashes + '\"'
    })
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

function Read-PostMessage {
    param([System.Diagnostics.Process]$Post)
    $read = $Post.StandardOutput.ReadLineAsync()
    if (-not $read.Wait(8000)) { throw 'post_timeout' }
    $line = $read.Result
    if (-not $line -or $line.Length -gt 16384) { throw 'post_message_invalid' }
    return $line | ConvertFrom-Json -ErrorAction Stop
}

function Test-AbsolutePath {
    param([string]$Path)
    return $Path -cmatch '^[A-Za-z]:[\\/]' -and $Path -cnotmatch '[\x00-\x1f]'
}

function Test-OpaqueId {
    param([string]$Value)
    return $Value -cmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$'
}

function Test-ProjectLabel {
    param([string]$Value)
    return $Value.Length -ge 1 -and $Value.Length -le 240 -and $Value -cnotmatch '[\x00-\x1f]'
}

function Reserve-Notice {
    param([string]$StateDir, [string]$Ref)
    [void][System.IO.Directory]::CreateDirectory($StateDir)
    $directory = Get-Item -LiteralPath $StateDir
    if ($directory.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'state_directory_redirected' }
    $marker = Join-Path $StateDir "$Ref.attempt"
    try {
        $handle = [IO.File]::Open($marker, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    } catch [System.IO.IOException] {
        if ([IO.File]::Exists($marker)) { return $false }
        throw
    }
    try {
        $bytes = $utf8.GetBytes([DateTimeOffset]::UtcNow.ToString('o'))
        $handle.Write($bytes, 0, $bytes.Length)
        $handle.Flush($true)
    } finally {
        $handle.Dispose()
    }
    return $true
}

function Invoke-Sidecar {
    $config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not (Test-AbsolutePath $config.post_exe) -or -not (Test-AbsolutePath $config.post_home) -or
        -not (Test-AbsolutePath $config.state_dir) -or -not (Test-ProjectLabel $config.project) -or
        -not (Test-OpaqueId $config.scope) -or -not (Test-OpaqueId $config.native_id) -or
        -not (Test-Path -LiteralPath $config.post_exe -PathType Leaf) -or
        -not (Test-Path -LiteralPath $config.post_home -PathType Container)) {
        return @{ state = 'configuration_invalid' }
    }
    # The authorized App Sidecar supplies this helper. Do not configure a private endpoint.
    $helper = Get-Command -Name 'agentapi' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $helper) { return @{ state = 'unavailable' } }

    $args = @('--home', $config.post_home, '--operator', 'gui', 'antigravity-desktop',
        $config.project, $config.scope, $config.native_id)
    $info = [System.Diagnostics.ProcessStartInfo]::new($config.post_exe)
    $info.Arguments = ($args | ForEach-Object { Quote-ProcessArgument $_ }) -join ' '
    $info.WorkingDirectory = $config.post_home
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $utf8
    $info.StandardErrorEncoding = $utf8
    $post = [System.Diagnostics.Process]::new()
    $post.StartInfo = $info
    $started = $false
    try {
        $started = $post.Start()
        if (-not $started) { return @{ state = 'unavailable' } }
        $post.BeginErrorReadLine()
        $ready = Read-PostMessage $post
        if ($ready.method -cne 'gui/ready' -or $ready.params.platform -cne 'antigravity-desktop' -or
            $ready.params.kind -cne 'gui' -or $ready.params.proof_source -cne 'native_gui' -or
            -not (Test-OpaqueId $ready.params.thread_id) -or
            ($ready.params.native_id -and $ready.params.native_id -cne $config.native_id)) {
            return @{ state = 'protocol_error' }
        }
        $request = @{ jsonrpc = '2.0'; id = 1; method = 'gui/invoke'; params = @{
            native_id = $config.native_id; operation = 'next'; args = @{}
        } } | ConvertTo-Json -Compress -Depth 5
        $post.StandardInput.WriteLine($request)
        $post.StandardInput.Flush()

        $offer = Read-PostMessage $post
        if ($offer.jsonrpc -cne '2.0' -or $offer.id -ne 1 -or $offer.error) {
            return @{ state = 'protocol_error' }
        }
        if ($offer.result.state -ceq 'empty') { return @{ state = 'empty' } }
        $ref = $offer.result.ref
        $notice = $offer.result.notice
        if ($offer.result.state -cne 'available' -or $ref -cnotmatch '^[0-9a-f]{32}$' -or
            ($notice -cne "HJPOST/1 BIND $ref" -and $notice -cne "HJPOST/1 MAIL $ref")) {
            return @{ state = 'protocol_error' }
        }

        if (-not (Reserve-Notice $config.state_dir $ref)) {
            return @{ state = 'already_attempted'; ref = $ref }
        }
        try {
            $ErrorActionPreference = 'Continue'
            & $helper.Source 'send-message' $config.native_id $notice 2>&1 | Out-Null
            $helperCode = $LASTEXITCODE
            if ($helperCode -eq 0) { return @{ state = 'submitted_unverified'; ref = $ref } }
            return @{ state = 'unknown'; ref = $ref }
        } catch {
            return @{ state = 'unknown'; ref = $ref }
        } finally {
            $ErrorActionPreference = 'Stop'
        }
    } finally {
        if ($started) {
            try { $post.StandardInput.Close() } catch {}
            try {
                if (-not $post.WaitForExit(1500)) {
                    $post.Kill()
                    [void]$post.WaitForExit(1000)
                }
            } catch {}
        }
        $post.Dispose()
    }
}

try {
    $result = Invoke-Sidecar
} catch {
    $result = @{ state = 'protocol_error' }
}
$result | ConvertTo-Json -Compress
