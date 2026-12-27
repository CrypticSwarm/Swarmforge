#!/usr/bin/env bash
set -euo pipefail

choose_target_rc() {
    local requested="${OC_RC_FILE:-}"
    if [[ -n "$requested" ]]; then
        printf '%s' "$requested"
        return 0
    fi

    local shell_name
    shell_name="$(basename "${SHELL:-}")"

    local -a candidates=()
    case "$shell_name" in
        zsh)
            candidates+=("$HOME/.zshrc" "$HOME/.zprofile")
            ;;
        bash|sh)
            candidates+=("$HOME/.bashrc" "$HOME/.bash_profile")
            ;;
    esac

    local platform
    platform="$(uname -s 2>/dev/null || true)"
    if [[ "$platform" == "Darwin" ]]; then
        candidates+=("$HOME/.zshrc" "$HOME/.zprofile" "$HOME/.bash_profile" "$HOME/.bashrc")
    else
        candidates+=("$HOME/.bashrc" "$HOME/.bash_profile")
    fi

    candidates+=("$HOME/.profile")

    local dedup=()
    local candidate
    for candidate in "${candidates[@]}"; do
        [[ -z "$candidate" ]] && continue
        local seen=0
        local existing
        for existing in "${dedup[@]}"; do
            if [[ "$existing" == "$candidate" ]]; then
                seen=1
                break
            fi
        done
        if [[ $seen -eq 0 ]]; then
            dedup+=("$candidate")
        fi
    done

    if [[ ${#dedup[@]} -eq 0 ]]; then
        printf '%s' "$HOME/.bashrc"
        return 0
    fi

    for candidate in "${dedup[@]}"; do
        if [[ -f "$candidate" ]]; then
            printf '%s' "$candidate"
            return 0
        fi
    done

    printf '%s' "${dedup[0]}"
}

# Every path returns 0: a failed link must not fail the install.
link_command() {
    local script_dir="$1"
    local source="$script_dir/bin/swarmforge"
    local bin_dir="$HOME/.local/bin"
    local link="$bin_dir/swarmforge"

    if ! mkdir -p "$bin_dir" 2>/dev/null; then
        echo "Could not create $bin_dir; skipping the swarmforge link" >&2
        return 0
    fi

    # Only a real file is left alone; any symlink, dangling or not, is replaced below.
    if [[ -e "$link" && ! -L "$link" ]]; then
        echo "Not replacing $link: it is not a symlink" >&2
        return 0
    fi

    if ! ln -sfn "$source" "$link" 2>/dev/null; then
        echo "Could not create $link; skipping the swarmforge link" >&2
        return 0
    fi
    echo "Linked $link -> $source"

    case ":${PATH:-}:" in
        *":$bin_dir:"*) ;;
        *) echo "$bin_dir is not on PATH; add it to run swarmforge by name" >&2 ;;
    esac
}

# Appends LINE under the installer's marker unless TARGET already holds it; WHAT names it.
append_marked() {
    local target="$1"
    local line="$2"
    local what="$3"

    if grep -Fxq "$line" "$target" 2>/dev/null; then
        echo "$what already configured in $target"
        return 0
    fi

    {
        echo ""
        echo "# Added by Swarmforge installer"
        echo "$line"
    } >> "$target" || return 1
    echo "$what added to $target"
}

# Every path returns 0: completion is optional, so it must not fail the install.
add_completion() {
    local script_dir="$1"
    local target="$2"
    local shell_name
    case "$(basename "$target")" in
        .bashrc|.bash_profile) shell_name=bash ;;
        .zshrc|.zprofile) shell_name=zsh ;;
        *)
            echo "Not enabling shell completion: $target is not a bash or zsh rc file" >&2
            return 0
            ;;
    esac

    local completion_line
    printf -v completion_line 'eval "$(%q completion %s)"' "$script_dir/bin/swarmforge" "$shell_name"

    if ! append_marked "$target" "$completion_line" Completion; then
        echo "Could not write $target; skipping shell completion" >&2
    fi
    return 0
}

main() {
    if [[ -z "${HOME:-}" ]]; then
        echo "HOME is unset; nothing to install" >&2
        exit 1
    fi

    local script_dir
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

    link_command "$script_dir"

    local target
    target="$(choose_target_rc)"

    if [[ -z "$target" ]]; then
        echo "Unable to determine which shell rc file to update." >&2
        exit 1
    fi

    if [[ ! -f "$target" ]]; then
        touch "$target"
        echo "Created $target to hold shell customizations"
    fi

    local alias_line
    printf -v alias_line "alias oc='%q launch opencode'" "$script_dir/bin/swarmforge"
    append_marked "$target" "$alias_line" Alias

    add_completion "$script_dir" "$target"
}

main "$@"
