# Install Raccoon on Windows, in PowerShell:
#
#   irm https://raw.githubusercontent.com/jakemanger/raccoon/main/install.ps1 | iex
#
# Downloads raccoon.pyz from the latest release, checks it against its checksum, and puts it and
# a raccoon command in %LOCALAPPDATA%\raccoon, with that folder on your PATH. No admin rights needed.
#
# Raccoon runs on Python 3.9 or newer. If this PC doesn't have it, the script asks before installing
# Python 3.14 with python.org's own installer, just for your account (checked against the checksum
# below). Say no and nothing is installed, so you can install Python your own way and run this again.
#
# $env:RACCOON_VERSION = 'v0.1.0' installs that release instead of the latest.
# $env:RACCOON_INSTALL_PYTHON = 'yes' or 'no' answers the Python question ahead of time.

function Install-Raccoon {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'        # the progress bar makes downloads crawl
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $repo = 'jakemanger/raccoon'
    $version = if ($env:RACCOON_VERSION) { $env:RACCOON_VERSION } else { 'latest' }
    if ($env:RACCOON_FROM) { $base = $env:RACCOON_FROM }       # a folder or URL holding raccoon.pyz (for tests)
    elseif ($version -eq 'latest') { $base = "https://github.com/$repo/releases/latest/download" }
    else { $base = "https://github.com/$repo/releases/download/$version" }

    $pyVersion = '3.14.10'
    $pySums = @{        # SHA-256 of python.org's python-3.14.10-<arch>.exe
        amd64 = '92480239264744fe0386a1bd8275786fefa126e3129e56a68e22b52c73329965'
        arm64 = '5b9547e4edae2f6fb2fbfec5e26cf91b4ea191e3b07f7727d5a2c5c2cca93ed3'
    }

    $root = Join-Path $env:LOCALAPPDATA 'raccoon'
    $bin = Join-Path $root 'bin'
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("raccoon-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null

    function Get-File($name, $from, $to) {
        if ($from -match '^https?://') { Invoke-WebRequest -UseBasicParsing -Uri "$from/$name" -OutFile $to }
        else { Copy-Item -LiteralPath (Join-Path $from $name) -Destination $to }
    }
    function Get-Sha256($path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant() }
    # In the .cmd launcher, %LOCALAPPDATA% rather than the path itself, which may have letters cmd can't read.
    function Get-CmdPath($path) {
        foreach ($name in 'LOCALAPPDATA', 'APPDATA', 'USERPROFILE') {
            $value = [Environment]::GetEnvironmentVariable($name)
            if ($value -and $path.StartsWith($value.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
                return "%$name%" + $path.Substring($value.TrimEnd('\').Length)
            }
        }
        return $path
    }
    # Python 3.9 or newer that's already here. The Microsoft Store's stand-in "python" fails this test.
    function Find-Python {
        if ($env:RACCOON_PYTHON -eq 'none') { return $null }        # tests: behave as if there's none
        foreach ($try in @(@('py', '-3'), @('python3'), @('python'))) {
            $exe = $try[0]; $pre = @($try | Select-Object -Skip 1)
            if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
            try {
                $found = & $exe @pre -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2>$null
            } catch { continue }
            if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath "$found".Trim())) { return "$found".Trim() }
        }
        return $null
    }
    function Install-Python {
        $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
        $name = "python-$pyVersion-$arch.exe"
        $installer = Join-Path $tmp $name
        Write-Host "Downloading Python $pyVersion from python.org..."
        Get-File $name "https://www.python.org/ftp/python/$pyVersion" $installer
        if ((Get-Sha256 $installer) -ne $pySums[$arch]) { throw "Python's installer didn't match its checksum, so it wasn't run." }
        $target = Join-Path $env:LOCALAPPDATA ("Programs\Python\Python" + (($pyVersion -split '\.')[0..1] -join ''))
        Write-Host "Installing Python $pyVersion for your account (about a minute)..."
        $args_ = @('/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'InstallLauncherAllUsers=0', "TargetDir=`"$target`"")
        $run = Start-Process -FilePath $installer -ArgumentList $args_ -Wait -PassThru
        if ($run.ExitCode -ne 0) { throw "Python's installer stopped with code $($run.ExitCode)." }
        $python = Join-Path $target 'python.exe'
        if (-not (Test-Path -LiteralPath $python)) { throw "Python's installer finished, but $python isn't there." }
        Write-Host "Python $pyVersion is installed. It's a normal Python: find it in Settings > Apps."
        return $python
    }

    try {
        $python = Find-Python
        if (-not $python) {
            Write-Host "Raccoon needs Python 3.9 or newer, and this PC doesn't have it."
            $answer = $env:RACCOON_INSTALL_PYTHON
            if (-not $answer -and -not [Console]::IsInputRedirected) {
                $answer = Read-Host "Install Python $(($pyVersion -split '\.')[0..1] -join '.') from python.org now, just for your account? [Y/n]"
                if (-not $answer) { $answer = 'yes' }
            }
            if ($answer -notmatch '^\s*(y|yes)\s*$') {
                Write-Host "Nothing was installed. Get Python from https://www.python.org/downloads/ , then run this line again."
                return
            }
            $python = Install-Python
        }

        Get-File 'raccoon.pyz' $base (Join-Path $tmp 'raccoon.pyz')
        Get-File 'raccoon.pyz.sha256' $base (Join-Path $tmp 'raccoon.pyz.sha256')
        $want = ((Get-Content -LiteralPath (Join-Path $tmp 'raccoon.pyz.sha256') -Raw).Trim() -split '\s+')[0]
        if ((Get-Sha256 (Join-Path $tmp 'raccoon.pyz')) -ne $want) {
            throw "The download didn't match its checksum, so nothing was installed."
        }
        New-Item -ItemType Directory -Force -Path $root, $bin | Out-Null
        Copy-Item -LiteralPath (Join-Path $tmp 'raccoon.pyz') -Destination (Join-Path $root 'raccoon.pyz') -Force

        $run = "`"$(Get-CmdPath $python)`" `"$(Get-CmdPath "$root\raccoon.pyz")`""
        foreach ($name in 'raccoon', 'racoon') {
            Set-Content -LiteralPath (Join-Path $bin "$name.cmd") -Encoding Ascii -Value "@$run %*"
        }
        $installed = & (Join-Path $bin 'raccoon.cmd') --version
        if ($LASTEXITCODE -ne 0) { throw "Installed, but it didn't start. Try: $run --version" }

        # Put the folder on the PATH for new terminals, keeping the PATH's %VARIABLES% as they are.
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
        $old = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $onPath = @($old -split ';' | Where-Object { $_.TrimEnd('\') -ieq $bin })
        if (-not $onPath) {
            $new = if ($old) { "$($old.TrimEnd(';'));$bin" } else { $bin }
            $key.SetValue('Path', $new, [Microsoft.Win32.RegistryValueKind]::ExpandString)
            # Tell Windows the environment changed, so new terminals see it.
            [Environment]::SetEnvironmentVariable('RACCOON_INSTALLER', '1', 'User')
            [Environment]::SetEnvironmentVariable('RACCOON_INSTALLER', $null, 'User')
        }
        $key.Close()
        if (-not (@($env:Path -split ';') -contains $bin)) { $env:Path = "$env:Path;$bin" }

        Write-Host "$installed is installed. Run: raccoon"
        if (-not $onPath) { Write-Host "(Other terminals that are already open need restarting first.)" }
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Install-Raccoon
