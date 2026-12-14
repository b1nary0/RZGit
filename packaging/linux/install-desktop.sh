#!/usr/bin/env bash
# Installs RZGit's desktop entry and icons for the current user, so app launchers
# and menus list it with its icon. Run it again to reinstall (for example after moving
# the checkout or changing the icons); --uninstall removes everything it installed.
#
#   packaging/linux/install-desktop.sh [--uninstall]
#
# Files go under $XDG_DATA_HOME (default ~/.local/share):
#   applications/rzgit.desktop             this folder's template, Exec filled in
#   icons/hicolor/<N>x<N>/apps/rzgit.png   each icon PNG of the app, as it is
#   applications/.rzgit-installed          the list of files above, for the next run
#
# With xdg-utils (xdg-desktop-menu, xdg-icon-resource), they install the files and tell
# the desktop, whichever it is; without them the files are only copied, which desktops
# following the XDG specs pick up on their own (RZG-152).
#
# Environment:
#   RZGIT_EXEC              the program the entry starts (default: this checkout's .venv/bin/rzgit)
#   RZGIT_NO_CACHE_REFRESH  set to keep xdg-utils from refreshing the desktop's caches (the tests set it)
set -euo pipefail

app_id=rzgit
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
icons="$root/src/rzgit/ui/assets/icon"
entry="$data/applications/$app_id.desktop"

# Removes the files the last install of the app id $1 listed, one named file at a time.
# Only paths under $data that end in that id's entry or icon name are touched.
remove_listed() {
    local id="$1"
    local manifest="$data/applications/.$id-installed"
    [[ -f "$manifest" ]] || return 0
    local path
    while IFS= read -r path; do
        case "$path" in
            "$data"/applications/"$id".desktop | "$data"/icons/hicolor/*/apps/"$id".png)
                rm -f -- "$path" ;;
        esac
    done < "$manifest"
    rm -f -- "$manifest"
}

remove_installed() {
    remove_listed "$app_id"
}

have_xdg_utils() {
    command -v xdg-desktop-menu > /dev/null && command -v xdg-icon-resource > /dev/null
}

# Installs the entry file $1 (named $app_id.desktop) as $entry.
install_entry() {
    if have_xdg_utils; then
        xdg-desktop-menu install --mode user --novendor --noupdate "$1"
    else
        cp -f -- "$1" "$entry"
    fi
}

# Installs the PNG $1 as the $2 px icon, at $3.
install_icon() {
    if have_xdg_utils; then
        xdg-icon-resource install --mode user --novendor --noupdate --size "$2" "$1" "$app_id"
    else
        mkdir -p "$(dirname "$3")"
        cp -f -- "$1" "$3"
    fi
}

# After the files were installed or removed: one refresh of the desktop's menus and icons.
desktop_changed() {
    if have_xdg_utils && [[ -z "${RZGIT_NO_CACHE_REFRESH:-}" ]]; then
        xdg-desktop-menu forceupdate --mode user || true
        xdg-icon-resource forceupdate --mode user || true
    fi
}

install_all() {
    local exec_path="${RZGIT_EXEC:-$root/.venv/bin/rzgit}"
    if [[ ! -x "$exec_path" ]]; then
        echo "install-desktop: $exec_path isn't an executable. Set up the venv first (see README.md)," >&2
        echo "or point RZGIT_EXEC at the rzgit to start." >&2
        exit 1
    fi
    # An entry is one line per key: a newline (or any control character) would end Exec early.
    if [[ "$exec_path" == *[[:cntrl:]]* ]]; then
        echo "install-desktop: can't write $exec_path into the entry (it has a newline or another control character)." >&2
        exit 1
    fi
    # Exec's quoting rules: a path with any of these can't be written in plainly.
    if [[ "$exec_path" == *[\"\`\$\\]* ]]; then
        echo "install-desktop: can't write $exec_path into the entry (it has \" \` \$ or \\)." >&2
        exit 1
    fi

    remove_installed
    mkdir -p "$data/applications"
    local listed=()

    local template filled
    template="$(< "$here/$app_id.desktop")"
    # Exec writes a literal % as %%. The replacement is quoted, so bash 5.2's
    # patsub_replacement can't read an & in the path as "the matched text".
    local exec_field="${exec_path//"%"/%%}"
    # xdg-desktop-menu names the entry after its file: filled in under that name.
    filled="$(mktemp -d)"
    printf '%s\n' "${template//@EXEC@/"$exec_field"}" > "$filled/$app_id.desktop"
    install_entry "$filled/$app_id.desktop"
    rm -f -- "$filled/$app_id.desktop"
    rmdir -- "$filled"
    listed+=("$entry")

    local png name size target
    for png in "$icons"/rzgit-*.png; do
        name="$(basename "$png")"
        [[ "$name" =~ ^rzgit-([0-9]+)\.png$ ]] || continue
        size="${BASH_REMATCH[1]}"
        target="$data/icons/hicolor/${size}x${size}/apps/$app_id.png"
        install_icon "$png" "$size" "$target"
        listed+=("$target")
    done

    printf '%s\n' "${listed[@]}" > "$data/applications/.$app_id-installed"
    desktop_changed
    echo "Installed $entry and ${#listed[@]} files in all. Exec: $exec_path"
}

case "${1:-}" in
    "") install_all ;;
    --uninstall)
        remove_installed
        desktop_changed
        echo "Removed RZGit's desktop entry and icons from $data." ;;
    *)
        echo "usage: $0 [--uninstall]" >&2
        exit 2 ;;
esac
