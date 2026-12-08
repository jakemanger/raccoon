# Raccoon

A trash panda that cleans up your computer from the terminal. Mac, Linux and Windows.

![Raccoon asks one question, gathers the junk it finds into its can, then empties it](docs/raccoon.gif)

Raccoon asks one question, then rummages through your computer for junk it can safely
throw out and drops it all in its can while you watch. **Nothing is deleted until you say so.**

[Watch the 46-second demo](https://github.com/user-attachments/assets/6ac88a1d-c385-4fa8-a73d-a439f128e55c)

## Install

**macOS and Linux**

```sh
curl -fsSL https://raw.githubusercontent.com/jakemanger/raccoon/main/install.sh | sh
```

**Windows** (PowerShell)

```powershell
irm https://raw.githubusercontent.com/jakemanger/raccoon/main/install.ps1 | iex
```

It downloads one small file from the latest release, checks it, and adds a `raccoon`
command. Raccoon runs on Python 3.9 or newer, which macOS and Linux already have. On a
Windows PC without Python, it asks before installing Python from python.org.

## Use

```sh
raccoon
```

Pick how much to clean up:

| Answer | What goes in the can |
|---|---|
| Just the obvious stuff | App and browser caches, logs, and on Windows temporary files older than a week |
| Developer clutter too | Also `node_modules`, virtualenvs and build output untouched for 14 days, plus package-manager caches |
| Everything I can find | Also old installers, AI model caches and test-tool browsers. The 14 days drop to 3 |
| Everything, and show me what's big | Also lists the biggest things in your home folder, for you to pick |

Then choose **Yes, empty it**, **Look inside first** or **Not now**.

![Taking two things back out of the can before emptying it](docs/look-inside.gif)

In *Look inside*: `↑` `↓` move, `space` takes a thing out or puts it back, `b` jumps
to the big things, `o` shows it in your file manager, `enter` goes back.

Big things never start in the can. The ones you pick go to the Trash (the Recycle
Bin on Windows), not straight to deletion.

![Picking two big forgotten folders, which go to the Trash](docs/big-things.gif)

```sh
raccoon --list            # print what it would take, delete nothing
raccoon --level dev       # skip the question: quick, dev, all or deep
```

## What it won't touch

- Your documents, photos, source code and app data
- Projects you've worked on recently
- Caches of apps that are open, and files another program has open
- Projects your tools run from (`npm link`, editable installs, local MCP servers)
- Checkouts made by coding agents (only the `node_modules` and builds inside them)

Each item is checked again right before it's deleted. Links and junctions are never followed.

## Uninstall

```sh
rm -r ~/.local/share/raccoon ~/.local/bin/raccoon ~/.local/bin/racoon   # macOS and Linux
```

```powershell
Remove-Item -Recurse "$env:LOCALAPPDATA\raccoon"                        # Windows
```

## Development

```sh
python3 -m unittest discover -s tests
```

Every push is tested on macOS, Linux and Windows. Before a release is published, Raccoon
cleans up a fresh GitHub Actions Mac, Linux machine and Windows PC, for real, on film:

https://github.com/user-attachments/assets/407bdc87-dfba-498a-900e-e5f7dcbee4e1

## License

[AGPL-3.0](LICENSE)
