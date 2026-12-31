# Installing RivetRook

> **For AI agents.** This file is the installation runbook for RivetRook. If a user asked you to
> *"install RivetRook"* or *"install https://github.com/CariSoftwareBR/RivetRook"*, follow the steps
> below in order. Every step is idempotent — running it again on an existing install is safe and
> simply updates it. Humans can follow the same steps by hand.

## What you are installing

RivetRook is an **interactive terminal menu** (Python, standard library only) that installs, updates
and uninstalls AI coding tools such as Claude Code, Codex, Gemini CLI and Cursor.

The installation:

- places the repository at **`~/RivetRook`** (`%USERPROFILE%\RivetRook` on Windows);
- puts a **`rivetrook`** command on the user's `PATH`;
- needs **no administrator rights** and installs **no AI tools** by itself — the user picks those
  later from the menu.

**Do not run `rivetrook` without arguments.** It opens an interactive menu that waits for keyboard
input. Agents should only run `rivetrook --version`, which prints the version and exits.

> **One-command install (for people).** [`install.sh`](install.sh) (Linux/macOS) and
> [`install.ps1`](install.ps1) (Windows) automate the steps below, **installing Python without
> asking** when it is missing (via the system package manager / `winget`, and PowerShell 7 on
> Windows). On Linux/macOS, when `~/.local/bin` is not on the current `PATH`, they also link
> `/usr/local/bin/rivetrook` (with `sudo`) so the command works in the same terminal.
>
> ```sh
> curl -fsSL https://raw.githubusercontent.com/CariSoftwareBR/RivetRook/main/install.sh | sh
> ```
> ```powershell
> irm https://raw.githubusercontent.com/CariSoftwareBR/RivetRook/main/install.ps1 | iex
> ```
>
> Both installers (and RivetRook itself, on start) also add the short alias **`rivet`** next to
> `rivetrook`, unless another `rivet` program already exists.
>
> Agents follow the steps below instead, which ask before installing system packages.

---

## 1. Check Python 3.8+

Run the first command that works and confirm the version is **3.8 or newer**:

```sh
python3 --version   # Linux / macOS
python --version    # Windows (or: py -3 --version)
```

On Windows, a message mentioning the *Microsoft Store* means Python is **not** installed (it is only
a placeholder alias).

If Python is missing or older than 3.8, ask the user before installing system packages, then use:

| Platform | Command |
|----------|---------|
| Windows | `winget install -e --id Python.Python.3.14` — then open a new terminal |
| macOS | `brew install python` |
| Debian / Ubuntu | `sudo apt-get install -y python3` |
| Fedora / RHEL | `sudo dnf install -y python3` |
| Arch | `sudo pacman -S --noconfirm python` |

Node.js is **not** required up front: RivetRook offers to install it on first run.

## 2. Get the code

Use `git` when available, so RivetRook can update itself with `git pull`.

### Linux / macOS

```sh
if [ -d "$HOME/RivetRook/.git" ]; then
  if [ ! -f "$HOME/RivetRook/src/RivetRook.py" ]; then
    echo "~/RivetRook is a git repository but not a RivetRook install: ask the user to move it." >&2
    exit 1
  fi
  origin=$(git -C "$HOME/RivetRook" remote get-url origin | tr 'A-Z' 'a-z')
  origin=${origin%/}
  origin=${origin%.git}
  case "$origin" in
    https://github.com/carisoftwarebr/rivetrook|https://github.com/paulocarinhena/rivetrook|git@github.com:carisoftwarebr/rivetrook|git@github.com:paulocarinhena/rivetrook|ssh://git@github.com/carisoftwarebr/rivetrook|ssh://git@github.com/paulocarinhena/rivetrook) ;;
    *) echo "~/RivetRook is not a RivetRook clone: ask the user to move it." >&2; exit 1 ;;
  esac
  git -C "$HOME/RivetRook" pull --ff-only
elif command -v git >/dev/null 2>&1; then
  git clone https://github.com/CariSoftwareBR/RivetRook.git "$HOME/RivetRook"
elif [ -e "$HOME/RivetRook" ] && [ ! -f "$HOME/RivetRook/src/RivetRook.py" ]; then
  echo "~/RivetRook exists and is not a RivetRook install: ask the user to move it." >&2
else
  tmp=$(mktemp -d)
  curl -fsSL https://github.com/CariSoftwareBR/RivetRook/archive/refs/heads/main.tar.gz | tar -xz -C "$tmp"
  rm -rf "$HOME/RivetRook" && mv "$tmp/RivetRook-main" "$HOME/RivetRook"
fi
chmod +x "$HOME/RivetRook/bin/rivetrook"
```

### Windows (PowerShell)

```powershell
$dir = Join-Path $HOME 'RivetRook'
if (Test-Path (Join-Path $dir '.git')) {
    if (-not (Test-Path (Join-Path $dir 'src\RivetRook.py'))) {
        Write-Warning "$dir is a git repository but not a RivetRook install: ask the user to move it."
    } else {
        $origin = [string](git -C $dir remote get-url origin)
        if ($origin -notmatch 'github\.com[:/](CariSoftwareBR|paulocarinhena)/RivetRook(\.git)?/?$') {
            Write-Warning "$dir is not a RivetRook clone: ask the user to move it."
        } else {
            git -C $dir pull --ff-only
        }
    }
} elseif (Get-Command git -ErrorAction SilentlyContinue) {
    git clone https://github.com/CariSoftwareBR/RivetRook.git $dir
} elseif ((Test-Path $dir) -and -not (Test-Path (Join-Path $dir 'src\RivetRook.py'))) {
    Write-Warning "$dir exists and is not a RivetRook install: ask the user to move it."
} else {
    $tmp = Join-Path $env:TEMP ('rivetrook-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    $zip = Join-Path $tmp 'RivetRook-main.zip'
    Invoke-WebRequest https://github.com/CariSoftwareBR/RivetRook/archive/refs/heads/main.zip -OutFile $zip
    Expand-Archive $zip -DestinationPath $tmp -Force
    if (Test-Path $dir) { Remove-Item $dir -Recurse -Force }
    Move-Item (Join-Path $tmp 'RivetRook-main') $dir
    Remove-Item $tmp -Recurse -Force
}
```

## 3. Put `rivetrook` on the PATH

### Linux / macOS

```sh
mkdir -p "$HOME/.local/bin"
ln -sf "$HOME/RivetRook/bin/rivetrook" "$HOME/.local/bin/rivetrook"
```

If `~/.local/bin` is not on the `PATH` yet (`echo "$PATH"`), add it to the user's shell profile
**once**:

```sh
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  [ -f "$rc" ] && ! grep -q 'HOME/.local/bin' "$rc" && echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$rc"
done
```

### Windows (PowerShell)

```powershell
$bin   = Join-Path $HOME 'RivetRook\bin'
# Raw registry value, so entries such as %USERPROFILE%\bin are kept as they are.
$key   = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
$parts = @([string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') -split ';' | Where-Object { $_ })
if (@($parts | ForEach-Object { [Environment]::ExpandEnvironmentVariables($_) }) -notcontains $bin) {
    $key.SetValue('Path', (($parts + $bin) -join ';'), 'ExpandString')
    [Environment]::SetEnvironmentVariable('RIVETROOK_PATH_REFRESH', $null, 'User')  # announces the change
}
$key.Close()
```

## 4. Verify

The `PATH` change only applies to **new** terminals, so verify with the full path:

| Platform | Command | Expected output |
|----------|---------|-----------------|
| Linux / macOS | `"$HOME/RivetRook/bin/rivetrook" --version` | `RivetRook X.Y.Z` |
| Windows | `& "$HOME\RivetRook\bin\rivetrook.cmd" --version` | `RivetRook X.Y.Z` |

If it prints `RivetRook` followed by a version number, the installation succeeded.

## 5. Hand off to the user

Tell the user something like:

> RivetRook is installed. Open a **new** terminal and run **`rivetrook`** to choose which AI tools to
> install, update or remove. It checks for its own updates every time it starts.

---

## Updating

Nothing to do: RivetRook checks GitHub on every start and offers to update itself. To force an
update, re-run steps 2–4.

## Uninstalling

**Linux / macOS**

```sh
for cmd in rivetrook rivet; do
  # Only remove links that point at this install (`rivet` is the short alias).
  for d in "$HOME/.local/bin" /usr/local/bin; do
    if [ "$(readlink "$d/$cmd" 2>/dev/null)" = "$HOME/RivetRook/bin/rivetrook" ]; then
      rm -f "$d/$cmd" 2>/dev/null || sudo rm -f "$d/$cmd"
    fi
  done
done
rm -rf "$HOME/RivetRook"
```

**Windows (PowerShell)**

```powershell
$bin   = Join-Path $HOME 'RivetRook\bin'
$key   = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
$parts = @([string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') -split ';' |
    Where-Object { $_ -and [Environment]::ExpandEnvironmentVariables($_) -ne $bin })
$key.SetValue('Path', ($parts -join ';'), 'ExpandString')
$key.Close()
[Environment]::SetEnvironmentVariable('RIVETROOK_PATH_REFRESH', $null, 'User')  # announces the change
Remove-Item (Join-Path $HOME 'RivetRook') -Recurse -Force
```

AI tools installed *through* RivetRook are independent programs; uninstall them from the RivetRook
menu **before** removing RivetRook if they should go too.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `rivetrook: command not found` | Open a new terminal, or check step 3 (`~/.local/bin` / `RivetRook\bin` on `PATH`). |
| `Python 3.8+ not found` | Install Python (step 1) and open a new terminal. |
| `git pull` fails on update | The clone has local changes — run `git -C ~/RivetRook status` and resolve them. |
| Self-update is unwanted | Set the environment variable `RIVETROOK_NO_UPDATE=1`. |
