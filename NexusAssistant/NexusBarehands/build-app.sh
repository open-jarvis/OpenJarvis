#!/bin/bash
set -e

cd "$(dirname "$0")"

# Clean and build
swift build

# Create app bundle
APP_NAME="NexusBarehands"
BUNDLE_DIR="dist/${APP_NAME}.app"
rm -rf "$BUNDLE_DIR"
mkdir -p "$BUNDLE_DIR/Contents/MacOS"
mkdir -p "$BUNDLE_DIR/Contents/Resources"

# Copy executable
cp .build/out/Products/Debug/${APP_NAME} "$BUNDLE_DIR/Contents/MacOS/"

# Copy Info.plist
cp Sources/NexusBarehands/Info.plist "$BUNDLE_DIR/Contents/"

echo "Built $BUNDLE_DIR"
