# Skynet for iPhone

A native Swift app for iOS 18 or newer. XcodeGen makes the Xcode project from `project.yml`. Git ignores the
project. Set the deployment target, bundle ids and schemes only in `project.yml`.

```bash
brew install xcodegen just
just ios-generate                        # again after each pull, new file or changed string
just ios-check                           # generate, build, unit tests and the smoke test on a simulator
(cd ios/Packages/SkynetCore && swift test)   # also runs on Linux
ios/scripts/generate.d/tokens.sh && (cd ios/Packages/SkynetUI && swift test)   # also runs on Linux
```

## Layout

| Folder | Content |
| --- | --- |
| `App/` | App start, configuration, resources |
| `Features/<Name>/`, `Tests/<Name>/` | One feature and its tests |
| `Packages/SkynetCore/` | Logic with Foundation only; it builds on Linux |
| `Packages/SkynetUI/` | Shared visual parts |
| `Packages/SkynetAPI/` | Types of the server routes; Foundation only |
| `Generated/` in any folder | Generator output; Git ignores it |

The project takes whole folders. A new file or feature folder needs no change in `project.yml`.
`Tests/Smoke/` is not in the unit tests: it is for a UI test target.

## Variants

| Scheme | Name | Bundle id | URL scheme | API host |
| --- | --- | --- | --- | --- |
| `Skynet` | Skynet | `com.skynetml.ios` | `skynet-ios` | `api.skynetml.com` |
| `Skynet-Staging` | Skynet Staging | `com.skynetml.ios.staging` | `skynet-ios-staging` | `api-staging.skynetml.com` |

A build for an iPhone needs a signing team. Set `APPLE_TEAM_ID` in the shell before you generate the project, or select
the team in Xcode again each time after you generate it.

## Measure the chat list on an iPhone

The `Measure` configuration is optimized as a release build and has the measurement screen. It uses the staging
variant. Archives use the `Release-*` configurations, which do not contain the screen.

1. Run `just ios-generate`. Open `ios/Skynet.xcodeproj`. Select your signing team for the `Skynet` target.
2. Connect the iPhone. Turn off Low Power Mode. Select the `Skynet-Measure` scheme and run it.
3. Tap "Measure the chat list". The panel shows the open time.
4. Tap "Run 10 replays". Look at the text: it must appear in steps. Do not touch the list for about two minutes.
5. Then scroll up and down with fast swipes for 10 seconds. The scroll number counts only your scrolls.
6. Write the four numbers, the phone model and the iOS version in the pull request.

If one limit fails, build the same screen as a UIKit list with TextKit text and measure again. If both fail, stop.
