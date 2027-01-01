#!/usr/bin/env bash
# Build dssat-csm, the Rust version of DSSAT, and print the path of the program.
# Usage: build_rust.sh SOURCE_DIR TARGET_DIR
# Build messages go to stderr, the compiler version to TARGET_DIR/rustc.txt. An installed cargo of
# the pinned version is used; otherwise the official installer fetches it, after a check against the
# checksums below (rustup-init of RUSTUP_VERSION, from static.rust-lang.org).
set -euo pipefail
RUST_TOOLCHAIN=1.100.1
RUSTUP_VERSION=1.29.4
SOURCE=$(cd "$1" && pwd)
mkdir -p "$2"
TARGET=$(cd "$2" && pwd)
if ! cargo --version 2>/dev/null | grep -qF "cargo $RUST_TOOLCHAIN "; then
    case "$(uname -m)" in
        x86_64) SUM=dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13 ;;
        aarch64) SUM=62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125 ;;
        *) echo "No pinned Rust installer for $(uname -m); install cargo $RUST_TOOLCHAIN first" >&2; exit 2 ;;
    esac
    export RUSTUP_HOME="$TARGET/rustup" CARGO_HOME="$TARGET/cargo"
    INSTALLER="$TARGET/rustup-init"
    curl --fail --silent --show-error --location --proto '=https' --output "$INSTALLER" \
        "https://static.rust-lang.org/rustup/archive/$RUSTUP_VERSION/$(uname -m)-unknown-linux-gnu/rustup-init"
    printf '%s  %s\n' "$SUM" "$INSTALLER" | sha256sum --check >&2
    chmod 755 "$INSTALLER"
    "$INSTALLER" -y --profile minimal --default-toolchain "$RUST_TOOLCHAIN" --no-modify-path >&2
    export PATH="$CARGO_HOME/bin:$PATH"
fi
rustc --version > "$TARGET/rustc.txt"
cd "$SOURCE"
CARGO_TARGET_DIR="$TARGET/build" cargo build --release --locked -p dssat-cli --bin dssat-csm >&2
cp "$TARGET/build/release/dssat-csm" "$TARGET/dssat-csm"
rm -rf "$TARGET/build"
printf '%s\n' "$TARGET/dssat-csm"
