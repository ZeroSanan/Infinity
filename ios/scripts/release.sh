#!/bin/bash
# Signed Ad Hoc build → uploaded to the dashboard. Runs on GitHub's Mac (see ios/README.md).
# The app file is never attached to the run: this repository is public and the
# signing profile inside it lists the owner's device ids.
set -euo pipefail
cd "$(dirname "$0")/.."
for v in ASC_KEY_ID ASC_ISSUER_ID ASC_PRIVATE_KEY APPLE_TEAM_ID INFINITY_URL IOS_UPLOAD_TOKEN; do
  printf -v "$v" '%s' "$(printf '%s' "${!v:-}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  [ -n "${!v:-}" ] || { echo "::error::Missing GitHub secret $v (see ios/README.md)"; exit 1; }
done
case "$INFINITY_URL" in https://*) ;; *) echo "::error::INFINITY_URL must start with https://"; exit 1;; esac
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
KEY="$WORK/key.p8"; python3 scripts/check_secrets.py --write-key "$KEY"

# Infinity.xcodeproj comes from the step before (xcodegen generate)
[ -d Infinity.xcodeproj ] || xcodegen generate

# Archive without a certificate: a fresh machine would otherwise create a new development
# certificate on every run. The real signing happens in the export step.
ARCHIVE="$WORK/Infinity.xcarchive"
xcodebuild archive -project Infinity.xcodeproj -scheme Infinity -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$ARCHIVE" \
  CURRENT_PROJECT_VERSION="${GITHUB_RUN_NUMBER:-1}" DEVELOPMENT_TEAM="$APPLE_TEAM_ID" \
  CODE_SIGNING_ALLOWED=NO > "$WORK/archive.log" 2>&1 || { grep "error:" "$WORK/archive.log" | sort -u; tail -20 "$WORK/archive.log"; exit 1; }

# The export keeps the entitlements it finds in the binaries, so put them there.
APP="$ARCHIVE/Products/Applications/Infinity.app"
entitle() {   # entitle BUNDLE BUNDLE_ID
  cat > "$WORK/ent.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>application-identifier</key><string>$APPLE_TEAM_ID.$2</string>
<key>com.apple.developer.team-identifier</key><string>$APPLE_TEAM_ID</string>
<key>keychain-access-groups</key><array><string>$APPLE_TEAM_ID.com.zerosanan.infinity.shared</string></array>
</dict></plist>
P
  codesign --force --sign - --entitlements "$WORK/ent.plist" "$1"
}
entitle "$APP/PlugIns/InfinityWidget.appex" com.zerosanan.infinity.widget
entitle "$APP" com.zerosanan.infinity

cat > "$WORK/export.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>method</key><string>release-testing</string>
<key>signingStyle</key><string>automatic</string>
<key>teamID</key><string>$APPLE_TEAM_ID</string>
<key>thinning</key><string>&lt;none&gt;</string>
</dict></plist>
P
xcodebuild -exportArchive -archivePath "$ARCHIVE" -exportPath "$WORK/out" -exportOptionsPlist "$WORK/export.plist" \
  -allowProvisioningUpdates -authenticationKeyPath "$KEY" -authenticationKeyID "$ASC_KEY_ID" \
  -authenticationKeyIssuerID "$ASC_ISSUER_ID"

IPA="$(ls "$WORK"/out/*.ipa)"
rm -rf "$WORK/x" && mkdir "$WORK/x" && unzip -q "$IPA" -d "$WORK/x"
codesign -d --entitlements - --xml "$WORK/x/Payload/Infinity.app" 2>/dev/null | grep -q "infinity.shared" \
  || { echo "::error::The signed app lost its shared keychain; the widget could not sign in."; exit 1; }
echo "App size: $(du -h "$IPA" | cut -f1)"
printf 'header = "X-Upload-Token: %s"\n' "$IOS_UPLOAD_TOKEN" > "$WORK/curl.cfg"
curl -fsS --config "$WORK/curl.cfg" -H "Content-Type: application/octet-stream" --data-binary "@$IPA" "${INFINITY_URL%/}/ios/upload"
echo; echo "Uploaded. Open ${INFINITY_URL%/}/ios in Safari on the iPhone."
