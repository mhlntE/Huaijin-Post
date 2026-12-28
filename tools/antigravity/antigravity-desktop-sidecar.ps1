param(
    [Parameter(Mandatory = $true)][string]$ConfigPath,
    [switch]$InspectAttempt,
    [string]$MailRef,
    [switch]$Standby,
    [string]$RequestRef,
    [ValidateRange(1, 86400)][int]$StandbySeconds = 600
)

$cliMode = $PSBoundParameters.ContainsKey('MailRef')
$requestMode = $PSBoundParameters.ContainsKey('RequestRef')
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

function Get-AttemptPaths {
    param([string]$StateDir, [string]$Ref)
    if (Test-Path -LiteralPath $StateDir) {
        $directory = Get-Item -LiteralPath $StateDir
        if (-not $directory.PSIsContainer -or
            ($directory.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw 'state_directory_redirected'
        }
    }
    return @{
        marker = Join-Path $StateDir "$Ref.attempt"
        outcome = Join-Path $StateDir "$Ref.result.json"
    }
}

function Test-LocalAttempt {
    param($Paths)
    return (Test-Path -LiteralPath $Paths.marker) -or (Test-Path -LiteralPath $Paths.outcome)
}

function Read-LocalAttempt {
    param($Paths, [array]$Targets)
    $reply = @{ state = 'no_local_attempt'; evidence = 'local_adapter_only'; ref = $Targets[0].notice_ref }
    if (-not (Test-LocalAttempt $Paths)) { return $reply }
    $reply.state = 'unknown'
    try {
        $file = Get-Item -LiteralPath $Paths.outcome
        if ($file.PSIsContainer -or ($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -or
            $file.Length -gt 4096) { return $reply }
        $outcome = Get-Content -LiteralPath $Paths.outcome -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($target in $Targets) {
            $matchesTarget = if ($target.scope -ceq 'cli' -and -not $target.native_id) {
                Test-OpaqueId $outcome.native_id
            } else { $outcome.native_id -ceq $target.native_id }
            if ($outcome.ref -ceq $target.notice_ref -and $matchesTarget -and
                $outcome.project -ceq $target.project -and $outcome.scope -ceq $target.scope -and
                $outcome.state -ceq 'submitted_unverified') {
                $reply.state = 'submitted_unverified'
                break
            }
        }
    } catch {
        # The attempt may have run even when the outcome file is absent or incomplete.
    }
    return $reply
}

function Write-LocalOutcome {
    param($Paths, $Config, [string]$State)
    $document = @{
        ref = $Config.notice_ref
        native_id = $Config.native_id
        project = $Config.project
        scope = $Config.scope
        state = $State
    } | ConvertTo-Json -Compress
    $file = [IO.File]::Open($Paths.outcome, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $bytes = $utf8.GetBytes($document)
        $file.Write($bytes, 0, $bytes.Length)
        $file.Flush($true)
    } finally {
        $file.Dispose()
    }
}

function Reserve-Notice {
    param([string]$StateDir, $Paths)
    $directory = [System.IO.Directory]::CreateDirectory($StateDir)
    if ($directory.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'state_directory_redirected' }
    try {
        $handle = [IO.File]::Open($Paths.marker, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    } catch [System.IO.IOException] {
        if (Test-LocalAttempt $Paths) { return $false }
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

function Get-AgentApi {
    # The authorized App Sidecar supplies the App helper.
    Get-Command -Name 'agentapi' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
}

function Submit-LocalNotice {
    param($Helper, $Paths, $Target, [string]$Notice, [DateTimeOffset]$Deadline = [DateTimeOffset]::MaxValue)
    $ref = $Target.notice_ref
    if ([DateTimeOffset]::UtcNow -ge $Deadline) { return @{ state = 'expired'; ref = $ref } }
    if (-not (Reserve-Notice $Target.state_dir $Paths)) {
        return @{ state = 'already_attempted'; ref = $ref }
    }
    $state = 'unknown'
    try {
        if ([DateTimeOffset]::UtcNow -lt $Deadline -and
            (Send-OfficialNotice $Helper.Source $Target.native_id $Notice)) {
            $state = 'submitted_unverified'
        }
    } catch {
        # A failure after invocation does not show whether the App acted.
    }
    try {
        Write-LocalOutcome $Paths $Target $state
    } catch {
        $state = 'unknown'
    }
    return @{ state = $state; ref = $ref }
}

function New-CommandInfo {
    param([string]$Executable, [string[]]$Arguments)
    $info = [System.Diagnostics.ProcessStartInfo]::new($Executable)
    $info.Arguments = ($Arguments | ForEach-Object { Quote-ProcessArgument $_ }) -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $utf8
    return $info
}

function Send-OfficialNotice {
    param([string]$Executable, [string]$NativeId, [string]$Notice)
    $info = New-CommandInfo $Executable @('send-message', $NativeId, $Notice)
    $process = [System.Diagnostics.Process]::Start($info)
    try {
        $process.BeginOutputReadLine()
        $process.BeginErrorReadLine()
        if (-not $process.WaitForExit(12000)) {
            $process.Kill()
            return $false
        }
        return ($process.ExitCode -eq 0)
    } finally {
        $process.Dispose()
    }
}

function Read-CommandJson {
    param([string]$Executable, [string[]]$Arguments)
    $info = New-CommandInfo $Executable $Arguments
    $process = [System.Diagnostics.Process]::Start($info)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $diagnostics = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(8000)) {
            $process.Kill()
            throw 'command_timeout'
        }
        if ($process.ExitCode -ne 0 -or -not $output.Wait(1000) -or -not $diagnostics.Wait(1000) -or
            $output.Result.Length -gt 1048576) {
            throw 'command_result_invalid'
        }
        return $output.Result | ConvertFrom-Json -ErrorAction Stop
    } finally {
        $process.Dispose()
    }
}

function Get-CliRoute {
    param($Config, [string]$Ref)
    $argsList = @('--home', $Config.post_home, '--operator', 'cli-notice', 'antigravity-desktop', $Config.project_id, $Ref)
    $route = Read-CommandJson $Config.post_exe $argsList
    if ($route.ok -isnot [bool] -or -not $route.ok -or $route.ref -cne $Ref -or
        $route.platform -cne 'antigravity-desktop' -or $route.scope -cne $Config.project_id -or
        $route.kind -cnotin @('BIND', 'MAIL') -or $route.notice_ref -cnotmatch '^[0-9a-f]{32}$' -or
        ($route.kind -ceq 'BIND' -and $route.notice_ref -cne $Ref) -or
        ($route.kind -ceq 'MAIL' -and $route.notice_ref -ceq $Ref) -or
        -not (Test-OpaqueId $route.native_id)) { throw 'route_unverified' }
    foreach ($name in 'generation', 'seat_generation') {
        if (($route.$name -isnot [int] -and $route.$name -isnot [long]) -or $route.$name -lt 1) {
            throw 'route_unverified'
        }
    }
    return $route
}

function Test-CliConfig {
    param($Config)
    return (Test-OpaqueId $Config.project_id) -and $Config.project_id.Length -le 96 -and
        $null -eq $Config.seats
}

function Invoke-CliNotice {
    param($Config, [string]$Ref, [DateTimeOffset]$Deadline = [DateTimeOffset]::MaxValue)
    if ($Ref -cnotmatch '^[0-9a-f]{32}$' -or -not (Test-CliConfig $Config)) {
        return @{ state = 'configuration_invalid' }
    }
    $paths = Get-AttemptPaths $Config.state_dir $Ref
    $target = @{ notice_ref = $Ref; state_dir = $Config.state_dir; project = $Config.project_id; scope = 'cli' }
    if ($InspectAttempt) {
        # Local review must not contact either the post office or the native host.
        return Read-LocalAttempt $paths @($target)
    }
    if (Test-LocalAttempt $paths) { return @{ state = 'already_attempted'; ref = $Ref } }
    if (-not (Test-Path -LiteralPath $Config.post_exe -PathType Leaf) -or
        -not (Test-Path -LiteralPath $Config.post_home -PathType Container)) {
        return @{ state = 'configuration_invalid' }
    }
    $helper = Get-AgentApi
    if (-not $helper) { return @{ state = 'unavailable' } }
    try {
        $route = Get-CliRoute $Config $Ref
        $target.native_id = $route.native_id
        $result = Read-CommandJson $helper.Source @('get-conversation-metadata', $target.native_id)
        if ($result.response.conversationMetadata.metadata.projectId -cne $Config.project_id) {
            throw 'route_unverified'
        }
        $verified = Get-CliRoute $Config $Ref
        foreach ($field in 'native_id', 'notice_ref', 'kind', 'generation', 'seat_generation') {
            if ($verified.$field -cne $route.$field) { throw 'route_changed' }
        }
    } catch {
        return @{ state = 'route_unverified'; ref = $Ref }
    }
    $notice = 'HJPOST/1 ' + $route.kind + ' ' + $route.notice_ref
    return Submit-LocalNotice $helper $paths $target $notice $Deadline
}

function Get-StandbyName {
    param([string]$StateDir, [string]$ProjectId)
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $directory = [IO.Path]::GetFullPath($StateDir).TrimEnd([char[]]@('\', '/')).ToUpperInvariant()
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $hash.ComputeHash($utf8.GetBytes($sid + ':' + $directory + ':' + $ProjectId))
        return 'hjpost-antigravity-' + [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
    } finally { $hash.Dispose() }
}

function New-StandbyPipe {
    param([string]$Name)
    $security = [IO.Pipes.PipeSecurity]::new()
    $security.SetAccessRuleProtection($true, $false)
    $rights = [IO.Pipes.PipeAccessRights]::FullControl
    $network = [Security.Principal.SecurityIdentifier]::new('S-1-5-2')
    $security.AddAccessRule([IO.Pipes.PipeAccessRule]::new($network, $rights, 'Deny'))
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $security.AddAccessRule([IO.Pipes.PipeAccessRule]::new($account, $rights, 'Allow'))
    return [IO.Pipes.NamedPipeServerStream]::new($Name, 'InOut', 1, 'Message', 'Asynchronous', 256, 256, $security)
}

function Read-StandbyPacket {
    param($Pipe, [int]$Size, [int]$TimeoutMs)
    $buffer = [byte[]]::new($Size + 1)
    $read = $Pipe.ReadAsync($buffer, 0, $buffer.Length)
    if (-not $read.Wait($TimeoutMs)) { throw 'pipe_timeout' }
    if ($read.Result -eq $Size -and $Pipe.IsMessageComplete) {
        return [Text.Encoding]::ASCII.GetString($buffer, 0, $read.Result)
    }
}

function Get-StandbyRemaining {
    param([DateTimeOffset]$Deadline)
    return [Math]::Max(0, [int][Math]::Ceiling(($Deadline - [DateTimeOffset]::UtcNow).TotalMilliseconds))
}

function Invoke-StandbyConnection {
    param($Pipe, $Config, [DateTimeOffset]$Deadline)
    try {
        $ref = Read-StandbyPacket $Pipe 32 ([Math]::Min(3000, (Get-StandbyRemaining $Deadline)))
        $state = 'configuration_invalid'
        if ($ref -cmatch '^[0-9a-f]{32}$') {
            if ((Get-StandbyRemaining $Deadline) -eq 0) {
                $state = 'expired'
            } else {
                $state = (Invoke-CliNotice $Config $ref $Deadline).state
            }
        }
        $reply = $utf8.GetBytes((@{ state = $state } | ConvertTo-Json -Compress) + "`n")
        $Pipe.Write($reply, 0, $reply.Length)
        $Pipe.Flush()
        $ack = Read-StandbyPacket $Pipe 1 3000
        if ($ack -cne 'A' -or $state -ceq 'unknown') { return 'closed_unknown' }
    } catch { return 'closed_unknown' }
}

function Invoke-Standby {
    param($Config)
    if (-not $env:ANTIGRAVITY_EXECUTABLE_DATA_DIR -or -not (Get-AgentApi)) {
        return @{ state = 'unavailable' }
    }
    $directory = [IO.Directory]::CreateDirectory($Config.state_dir)
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'state_directory_redirected' }
    $lockPath = Join-Path $directory.FullName 'antigravity-standby.lock'
    try {
        $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] {
        if (Test-Path -LiteralPath $lockPath) { return @{ state = 'already_running' } }
        throw
    }
    try {
        $pipe = New-StandbyPipe (Get-StandbyName $directory.FullName $Config.project_id)
        try {
            $pipe.ReadMode = 'Message'
            $deadline = [DateTimeOffset]::UtcNow.AddSeconds($StandbySeconds)
            [Console]::WriteLine('{"state":"standby_ready"}')
            while ((Get-StandbyRemaining $deadline) -gt 0) {
                $connect = $pipe.WaitForConnectionAsync()
                if (-not $connect.Wait((Get-StandbyRemaining $deadline))) { break }
                $terminal = Invoke-StandbyConnection $pipe $Config $deadline
                if ($terminal) { return @{ state = $terminal } }
                $pipe.Disconnect()
            }
            return @{ state = 'expired' }
        } finally { $pipe.Dispose() }
    } finally { $lock.Dispose() }
}

function Request-StandbyNotice {
    param($Config, [string]$Ref)
    if ($Ref -cnotmatch '^[0-9a-f]{32}$') { return @{ state = 'configuration_invalid' } }
    $sent = $false
    $pipe = [IO.Pipes.NamedPipeClientStream]::new('.', (Get-StandbyName $Config.state_dir $Config.project_id), 'InOut', 'Asynchronous')
    try {
        $pipe.Connect(1500)
        $reader = [IO.StreamReader]::new($pipe, $utf8, $false, 256, $true)
        try {
            $request = [Text.Encoding]::ASCII.GetBytes($Ref)
            $sent = $true
            $pipe.Write($request, 0, $request.Length)
            $pipe.Flush()
            $read = $reader.ReadLineAsync()
            if (-not $read.Wait(45000) -or -not $read.Result -or $read.Result.Length -gt 128) {
                return @{ state = 'unknown' }
            }
            $response = $read.Result | ConvertFrom-Json
            if ($response.state -cnotin @('configuration_invalid', 'route_unverified', 'already_attempted',
                'unavailable', 'expired', 'submitted_unverified', 'unknown')) {
                return @{ state = 'unknown' }
            }
            $pipe.WriteByte(65)
            $pipe.Flush()
            return @{ state = $response.state }
        } finally {
            try { $reader.Dispose() } catch {}
        }
    } catch {
        if ($sent) { return @{ state = 'unknown' } }
        return @{ state = 'unavailable' }
    } finally { $pipe.Dispose() }
}

function Invoke-Sidecar {
    $config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not (Test-AbsolutePath $config.post_exe) -or -not (Test-AbsolutePath $config.post_home) -or
        -not (Test-AbsolutePath $config.state_dir)) {
        return @{ state = 'configuration_invalid' }
    }
    if ($Standby -or $requestMode) {
        if ($cliMode -or $InspectAttempt -or ($Standby -and $requestMode) -or -not (Test-CliConfig $config)) {
            return @{ state = 'configuration_invalid' }
        }
        if ($Standby) { return Invoke-Standby $config }
        return Request-StandbyNotice $config $RequestRef
    }
    if ($cliMode) { return Invoke-CliNotice $config $MailRef }
    if (-not (Test-ProjectLabel $config.project) -or
        -not (Test-OpaqueId $config.scope) -or -not (Test-OpaqueId $config.native_id) -or
        $config.notice_ref -cnotmatch '^[0-9a-f]{32}$') {
        return @{ state = 'configuration_invalid' }
    }
    $paths = Get-AttemptPaths $config.state_dir $config.notice_ref
    if ($InspectAttempt) { return Read-LocalAttempt $paths @($config) }
    if (Test-LocalAttempt $paths) {
        return @{ state = 'already_attempted'; ref = $config.notice_ref }
    }
    if (-not (Test-Path -LiteralPath $config.post_exe -PathType Leaf) -or
        -not (Test-Path -LiteralPath $config.post_home -PathType Container)) {
        return @{ state = 'configuration_invalid' }
    }
    $helper = Get-AgentApi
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
            native_id = $config.native_id; operation = 'next'; args = @{ ref = $config.notice_ref }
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
        if ($offer.result.state -cne 'available' -or $ref -cne $config.notice_ref -or
            ($notice -cne "HJPOST/1 BIND $ref" -and $notice -cne "HJPOST/1 MAIL $ref")) {
            return @{ state = 'protocol_error' }
        }

        return Submit-LocalNotice $helper $paths $config $notice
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
