#!/bin/sh
# Install Raccoon on macOS or Linux:
#
#   curl -fsSL https://raw.githubusercontent.com/jakemanger/raccoon/main/install.sh | sh
#
# Downloads raccoon.pyz from the latest release, checks it against its checksum, keeps it in
# ~/.local/share/raccoon and puts the raccoon command in ~/.local/bin. Runs it with the
# Python 3.9 or newer that macOS and Linux already have. Nothing else is downloaded.
#
# RACCOON_VERSION=v0.1.0 installs that release instead of the latest.
set -eu

repo="jakemanger/raccoon"
version="${RACCOON_VERSION:-latest}"
if [ -n "${RACCOON_FROM:-}" ]; then
    base="$RACCOON_FROM"                     # a folder or URL holding raccoon.pyz (for tests)
elif [ "$version" = latest ]; then
    base="https://github.com/$repo/releases/latest/download"
else
    base="https://github.com/$repo/releases/download/$version"
fi
share="${XDG_DATA_HOME:-$HOME/.local/share}/raccoon"
bin="$HOME/.local/bin"

fail() {
    printf 'raccoon: %s\n' "$*" >&2
    exit 1
}

python=""
for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python; do
    path=$(command -v "$name" 2>/dev/null) || continue
    if "$path" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
        python="$path"
        break
    fi
done
if [ -z "$python" ]; then
    if [ "$(uname -s)" = Darwin ]; then
        fail "Raccoon needs Python 3.9 or newer, which comes with Apple's command line tools. Run: xcode-select --install, then run this again."
    fi
    fail "Raccoon needs Python 3.9 or newer. Install python3 with your package manager (for example: sudo apt install python3), then run this again."
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

fetch() {
    case "$base" in
        http://* | https://*)
            if command -v curl >/dev/null 2>&1; then
                curl -fsSL "$base/$1" -o "$tmp/$1"
            elif command -v wget >/dev/null 2>&1; then
                wget -q -O "$tmp/$1" "$base/$1"
            else
                fail "needs curl or wget to download."
            fi ;;
        *) cp "$base/$1" "$tmp/$1" ;;
    esac || fail "couldn't download $1 from $base"
}
fetch raccoon.pyz
fetch raccoon.pyz.sha256

want=$(cut -d ' ' -f 1 < "$tmp/raccoon.pyz.sha256")
got=$("$python" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$tmp/raccoon.pyz")
[ "$got" = "$want" ] || fail "the download didn't match its checksum, so nothing was installed."

mkdir -p "$share" "$bin"
cp "$tmp/raccoon.pyz" "$share/raccoon.pyz.new"
mv -f "$share/raccoon.pyz.new" "$share/raccoon.pyz"
cat > "$bin/raccoon.new" <<EOF
#!/bin/sh
exec "$python" "$share/raccoon.pyz" "\$@"
EOF
chmod +x "$bin/raccoon.new"
mv -f "$bin/raccoon.new" "$bin/raccoon"
ln -sf raccoon "$bin/racoon"                 # for the spelling everyone types

installed=$("$bin/raccoon" --version) || fail "installed, but it didn't start. Try: $python $share/raccoon.pyz --version"

case ":$PATH:" in
    *":$bin:"*) printf '%s is installed. Run: raccoon\n' "$installed"; exit 0 ;;
esac

# ~/.local/bin isn't on the PATH yet: add it for new terminals. ($HOME is written as is.)
# shellcheck disable=SC2016
line='export PATH="$HOME/.local/bin:$PATH"'
# shellcheck disable=SC2016
case "$(basename "${SHELL:-sh}")" in
    zsh) profile="${ZDOTDIR:-$HOME}/.zshrc" ;;
    bash) if [ "$(uname -s)" = Darwin ]; then profile="$HOME/.bash_profile"; else profile="$HOME/.bashrc"; fi ;;
    fish) profile="$HOME/.config/fish/conf.d/raccoon.fish"; line='fish_add_path -g $HOME/.local/bin' ;;
    *) profile="$HOME/.profile" ;;
esac
if [ "${RACCOON_NO_MODIFY_PATH:-}" != 1 ]; then
    mkdir -p "$(dirname "$profile")"
    grep -qsF "$line" "$profile" || printf '\n# Added by the Raccoon installer\n%s\n' "$line" >> "$profile"
    printf '%s is installed. Added ~/.local/bin to your PATH in %s.\n' "$installed" "$profile"
    printf 'Open a new terminal, then run: raccoon\n'
else
    printf '%s is installed in %s, which is not on your PATH.\n' "$installed" "$bin"
fi
