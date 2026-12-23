# Infinity for iPhone and iPad

SwiftUI app plus a price-alerts widget. It shows the dashboard's own data: Movers, charts with
Price Action setups, price alerts, signals and paper trading (practice only, never a real order).
A TradingView chart opens full screen from every coin and paper trade.
News is TradingView's feed; upcoming events come from the dashboard's `/api/events`. It needs iOS 17 or later, and no Mac: GitHub builds it.

## First install

1. **Server.** After this branch is merged, add `IOS_UPLOAD_TOKEN='…'` to `~/infinity/.env` (make one with
   `openssl rand -hex 32`) and run `sudo systemctl restart infinity-web`.
2. **Register your devices.** At developer.apple.com → Certificates, Identifiers & Profiles → Devices,
   add the UDID of the iPhone and the iPad. `<dashboard>/ios/udid`, opened in Safari on the device, shows it.
3. **Apple key.** At appstoreconnect.apple.com → Users and Access → Integrations → App Store Connect API,
   create a **team key** with the **Admin** role (signing in the cloud needs Admin). Download the `.p8` file;
   Apple offers it only once.
4. **GitHub secrets.** In the repository: Settings → Secrets and variables → Actions:

   | Secret | Value |
   |---|---|
   | `ASC_KEY_ID` | Key ID, next to the key |
   | `ASC_ISSUER_ID` | Issuer ID, above the list of keys |
   | `ASC_PRIVATE_KEY` | The whole text of the `.p8` file |
   | `APPLE_TEAM_ID` | developer.apple.com → Membership details |
   | `INFINITY_URL` | The dashboard's address, starting with `https://` |
   | `IOS_UPLOAD_TOKEN` | The same value as on the server |

5. **Build.** Actions → iOS app → Run workflow. Then open `<dashboard>/ios` in Safari on the device and tap Install.

A signed build works for up to one year. Run the workflow again for a new version, or after adding a device.

## Working on it

- `project.yml` is the project; `xcodegen generate` writes `Infinity.xcodeproj` (not committed).
- `Shared/` is compiled into both the app and the widget. `Vault.swift` holds the login in a shared keychain group.
- Debug builds started with `-demo` use `Infinity/Demo/*.json` instead of a server
  (`python3 ios/scripts/make_demo_data.py` regenerates it). `-screen movers|coin|alerts|signals|paper|ticket|news|login|widget` picks a screen.
- Pushes to `ios-app` compile the app and attach simulator screenshots to the run.
- This repository is public: never commit keys, and never attach the signed app to a run.
