# Install Raccoon on Windows, in PowerShell:
#
#   irm https://raw.githubusercontent.com/jakemanger/raccoon/main/install.ps1 | iex
#
# Downloads raccoon.pyz from the latest release, checks it against its checksum, and puts it and
# a raccoon command in %LOCALAPPDATA%\raccoon, with that folder on your PATH. Runs it with your
# Python 3.9 or newer. Without one, it fetches a private copy of Python from python.org (checked
# against the checksum below) that only Raccoon uses. No admin rights needed.
#
# $env:RACCOON_VERSION = 'v0.1.0' installs that release instead of the latest.

function Install-Raccoon {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'        # the progress bar makes downloads crawl
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $repo = 'jakemanger/raccoon'
    $version = if ($env:RACCOON_VERSION) { $env:RACCOON_VERSION } else { 'latest' }
    if ($env:RACCOON_FROM) { $base = $env:RACCOON_FROM }       # a folder or URL holding raccoon.pyz (for tests)
    elseif ($version -eq 'latest') { $base = "https://github.com/$repo/releases/latest/download" }
    else { $base = "https://github.com/$repo/releases/download/$version" }

    $root = Join-Path $env:LOCALAPPDATA 'raccoon'
    $bin = Join-Path $root 'bin'
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("raccoon-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Force -Path $root, $bin, $tmp | Out-Null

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

    try {
        # Python 3.9 or newer that's already here. The Microsoft Store's stand-in "python" fails this test.
        $python = $null
        if ($env:RACCOON_PYTHON -ne 'own') {
            foreach ($try in @(@('py', '-3'), @('python3'), @('python'))) {
                $exe = $try[0]; $pre = @($try | Select-Object -Skip 1)
                if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
                try {
                    $found = & $exe @pre -c "import sys; print(sys.executable if sys.version_info >= (3, 9) else '')" 2>$null
                } catch { continue }
                if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath "$found".Trim())) { $python = "$found".Trim(); break }
            }
        }

        Get-File 'raccoon.pyz' $base (Join-Path $tmp 'raccoon.pyz')
        Get-File 'raccoon.pyz.sha256' $base (Join-Path $tmp 'raccoon.pyz.sha256')
        $want = ((Get-Content -LiteralPath (Join-Path $tmp 'raccoon.pyz.sha256') -Raw).Trim() -split '\s+')[0]
        if ((Get-Sha256 (Join-Path $tmp 'raccoon.pyz')) -ne $want) {
            throw "The download didn't match its checksum, so nothing was installed."
        }
        Copy-Item -LiteralPath (Join-Path $tmp 'raccoon.pyz') -Destination (Join-Path $root 'raccoon.pyz') -Force

        if ($python) {
            $run = "`"$(Get-CmdPath $python)`" `"$(Get-CmdPath "$root\raccoon.pyz")`""
        } else {
            $pyVersion = '3.14.10'
            $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
            $sums = @{
                amd64 = '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159'
                arm64 = 'bbe116bb1248820359cbf25127ac5c7794ea161869d83686cfbc9a45203ff836'
            }
            $pyDir = Join-Path $root 'python'
            if (-not (Test-Path -LiteralPath (Join-Path $pyDir 'python.exe'))) {
                Write-Host "No Python 3.9 or newer here, so fetching a private copy of Python $pyVersion for Raccoon."
                $zip = Join-Path $tmp 'python.zip'
                Get-File "python-$pyVersion-embed-$arch.zip" "https://www.python.org/ftp/python/$pyVersion" $zip
                if ((Get-Sha256 $zip) -ne $sums[$arch]) { throw "Python's download didn't match its checksum, so nothing was installed." }
                if (Test-Path -LiteralPath $pyDir) { Remove-Item -LiteralPath $pyDir -Recurse -Force }
                Expand-Archive -LiteralPath $zip -DestinationPath $pyDir
            }
            # This Python reads its module path from the ._pth file only: add raccoon.pyz to it.
            $pth = Get-ChildItem -LiteralPath $pyDir -Filter 'python*._pth' | Select-Object -First 1
            $lines = @(Get-Content -LiteralPath $pth.FullName)
            if ($lines -notcontains '..\raccoon.pyz') { Add-Content -LiteralPath $pth.FullName -Value '..\raccoon.pyz' }
            $run = "`"$(Get-CmdPath "$pyDir\python.exe")`" -m raccoon"
        }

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
