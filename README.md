# Raccoon

A trash panda that cleans up your computer from the terminal. Mac, Linux and Windows.

![Raccoon asks one question, tosses caches and stale build folders into its can, then empties it](docs/raccoon.gif)

Raccoon asks one question, then tosses caches, stale `node_modules` and old build
folders into its can while you watch. **Nothing is deleted until you say so.**

[Watch the 46-second demo](docs/demo.mp4)

## Install

Raccoon needs Python 3.9 or newer and installs with [uv](https://docs.astral.sh/uv/).

**macOS** (Python comes with Apple's command line tools)

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install git+https://github.com/jakemanger/raccoon
```

**Linux**

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install git+https://github.com/jakemanger/raccoon
```

**Windows** (PowerShell, then run Raccoon in Windows Terminal)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
uv tool install git+https://github.com/jakemanger/raccoon
```

Already have pipx? `pipx install git+https://github.com/jakemanger/raccoon` works on all three.

**Try it without installing.** This prints what it would take and deletes nothing:

```sh
uvx --from git+https://github.com/jakemanger/raccoon raccoon --list
```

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
uv tool uninstall raccoon-clean     # or: pipx uninstall raccoon-clean
```

## Development

```sh
python3 -m unittest discover -s tests
```

Every push is tested on macOS, Linux and Windows. Before a release is published, Raccoon
cleans up a fresh GitHub Actions machine on all three, for real, on film. Watch it on the
[Mac](docs/runner-macos.mp4), [Linux machine](docs/runner-linux.mp4) and [Windows PC](docs/runner-windows.mp4).

## License

[AGPL-3.0](LICENSE)
