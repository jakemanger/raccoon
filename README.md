# Raccoon

A trash panda that cleans up your Mac from the terminal.

![Raccoon asks one question, tosses caches and stale build folders into its can, then empties it](docs/raccoon.gif)

Raccoon asks one question, then tosses caches, stale `node_modules` and old build
folders into its can while you watch. **Nothing is deleted until you say so.**

[Watch the 46-second demo](docs/demo.mp4)

## Install

**macOS** (Python 3.9 or newer, which comes with Apple's command line tools)

```sh
uv tool install git+https://github.com/jakemanger/raccoon
```

**Or with pipx**

```sh
pipx install git+https://github.com/jakemanger/raccoon
```

**Try it without installing.** This prints what it would take and deletes nothing:

```sh
uvx --from git+https://github.com/jakemanger/raccoon raccoon --list
```

**Linux and Windows:** not yet. Raccoon's rules and Trash handling are written for
macOS, so on other systems it says so and stops.

## Use

```sh
raccoon
```

Pick how much to clean up:

| Answer | What goes in the can |
|---|---|
| Just the obvious stuff | App caches and logs |
| Developer clutter too | Also `node_modules`, virtualenvs and build output untouched for 14 days, plus package-manager and Xcode caches |
| Everything I can find | Also old installers, AI model caches and test-tool browsers. The 14 days drop to 3 |
| Everything, and show me what's big | Also lists the biggest things in your home folder, for you to pick |

Then choose **Yes, empty it**, **Look inside first** or **Not now**.

![Taking two things back out of the can before emptying it](docs/look-inside.gif)

In *Look inside*: `↑` `↓` move, `space` takes a thing out or puts it back, `b` jumps
to the big things, `o` shows it in Finder, `enter` goes back.

Big things never start in the can. The ones you pick go to the Trash, not straight
to deletion.

![Picking two big forgotten folders, which go to the Trash](docs/big-things.gif)

```sh
raccoon --list            # print what it would take, delete nothing
raccoon --level dev       # skip the question: quick, dev, all or deep
```

## What it won't touch

- Your documents, photos, source code and app data
- Projects you've worked on recently
- Caches of apps that are open
- Projects your tools run from (`npm link`, editable installs, local MCP servers)
- Checkouts made by coding agents (only the `node_modules` and builds inside them)

Each item is checked again right before it's deleted, and symlinks are never followed.

## Uninstall

```sh
uv tool uninstall raccoon-clean     # or: pipx uninstall raccoon-clean
```

## Development

```sh
python3 -m unittest discover -s tests
```

## License

[AGPL-3.0](LICENSE)
