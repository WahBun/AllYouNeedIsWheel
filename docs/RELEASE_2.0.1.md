# Wheel: v2.0.1

**iPhone and Apple Watch 2.0.1 (11)** · **Mac terminal 2.0.1 (12)** · Web 2.0.0

## Charts

- iPhone applies changes to the active candle and keeps the visible range steady when you browse history. Updated bars replace the matching time slot. Quotes and the phone clock cannot create candles.
- Each chart checks the contract, session, interval and account context. On a reconnect, an older snapshot cannot replace a newer active candle. A missing stream update triggers resynchronization.
- The Mac terminal updates the five-minute main chart independently of secondary views. For stocks, a valid average cost per share can restore the position line when the instrument catalog omits the multiplier.

## Orders

- After reconnecting, iPhone reads current orders and then reconciles fills. If fill history is temporarily unavailable, current orders can keep refreshing.
- A manual quantity belongs to its original draft. Join checks the displayed quote and ticket details again before submission. The existing trading lock, confirmation settings and broker order workflow remain in effect.
- The previous default distance pair for take profit and stop loss migrates once to amount mode with 300 for each. Custom distances and modes are preserved. The migration leaves the enable switches and working orders alone.

## Downloads and installation

- **iPhone and Apple Watch**. Verify `Wheel-iPhone-Watch-2.0.1-build11-Xcode.zip` with `shasum -a 256 -c SHA256SUMS-iOS.txt` in the download folder. Extract it, open `ios/Wheel.xcodeproj` and choose the Wheel scheme. See `ios/README.md` for personal signing and installation. To reproduce this build from Git, select tag `v2.0.1`. Automatic renewal follows the branch configured on the signing Mac.
- **[Download the Mac terminal DMG from the private release](https://github.com/WahBun/Pro-Paper-Terminal/releases/tag/v2.0.1)**. The Apple Silicon build targets macOS 15 and later. It is ad-hoc signed and has no Apple notarization. Use the SHA-256 file from the private release. Build 12 includes the daily chart fixes and replaces the earlier compatibility build 11.
- The existing mobile API remains compatible. This update requires no deployment or restart of the backend or Gateway. The browser client stays at 2.0.0.

## Verification

The iPhone simulator suite covered 316 tests, including chart recovery, draft quantities and order reconciliation. Generic device builds verified the iPhone package and its embedded Watch app. Offline Mac tests exercised the packaged charts, price labels and position lines. These checks used no live broker transactions.
