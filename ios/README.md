# Wheel iOS

原生 SwiftUI iPhone 客户端，最低 iOS 18.0，无外部 Swift 包依赖。项目定位、Docker Gateway、后端主机、Tailscale HTTPS、Flex 和手机安装的完整流程见[主 README](../README.md)。

## 构建与签名

打开 `Wheel.xcodeproj`，选择模拟器即可使用 Demo。真机签名在被忽略的 `Signing.local.xcconfig` 中配置：

```xcconfig
DEVELOPMENT_TEAM = YOUR_TEAM_ID
PRODUCT_BUNDLE_IDENTIFIER = com.yourname.wheel
```

该文件与 `Signing.xcconfig` 位于同一目录。不要把个人签名写入公共项目文件，也不要把后端地址硬编码进源码。

| Scheme | 用途 |
| --- | --- |
| Wheel | 开发、断点与模拟器测试，Run 附加 LLDB。 |
| Wheel Wireless | 日常真机体验，Debug 构建但 Run 不附加 LLDB；不是 Release 包，也不负责建立无线配对。 |

有线配对与签名正常后再启用无线 Run。App 的 Tailscale 后端访问和 Xcode 无线调试是两条独立链路。

## Sync the Pro Xcode checkout after a merge

On the Pro, run `/usr/bin/python3 ops/sync_pro_xcode.py --install "$PWD"` from the
official Wheel checkout. The login agent checks GitHub every 60 seconds while
the Mac is awake. The first run can request Documents access for **Wheel Xcode
Sync**. It uses the existing GitHub CLI login and Git credentials.

When the tip of `main` matches a merged PR, the helper fast-forwards
the local project. Active builds and Git operations defer the update. A conflict
keeps the local files in place. A macOS notification reports a successful update
or a blocking merge conflict. The last check and last applied PR are recorded in
`~/Library/Application Support/Wheel/XcodeSync/status.json`. Installation on the
physical iPhone is a separate user-initiated Run in Xcode.

To stop the agent, run `launchctl bootout "gui/$(id -u)/com.wahbun.wheel-pro-xcode-sync"`
and move `~/Library/LaunchAgents/com.wahbun.wheel-pro-xcode-sync.plist` out of
LaunchAgents. Rerun the installer to restore or update the local helper.

## Pro shortcut: iPhone Renew

Configure `watchDeviceUDID` to renew the iPhone and Apple Watch profiles together.
The shortcut builds one iPhone package with its signed Watch companion. When both
registered devices are connected to the Pro and unlocked, it installs the Watch
package followed by the iPhone package and verifies each installation. If either
device is unavailable, the signed packages are saved. Reopen the shortcut after
reconnecting both devices. A retry can reuse a recent verified build and checks
what each device already received.

To include the standalone watch mouse app, add this optional entry to the same
private configuration (use the locally preserved WatchPointer project and its
existing signed watch bundle identifier):

```json
"watchPointer": {
  "project": "/absolute/path/to/WatchPointer/Watch/WatchPointer.xcodeproj",
  "bundleID": "YOUR_EXISTING_POINTER_BUNDLE_ID"
}
```

With this entry, the existing **iPhone Renew** shortcut (and its SSH `renew`
action) handles all three installations. Wheel is built from the configured
GitHub branch. Both watch apps target the registered physical watch. The
standalone mouse app is built from the configured local project. Its Mac
receiver is untouched. Every result names the app and reports either its
verified expiration or the failed step. An independent installation can
finish even if another is blocked. Unlock or reconnect the affected device
and tap the same shortcut again. Recent signed builds are reused for the same
source and device. An installation is verified against the app location and
profile UUID on that device. Per-run details are saved in `result.json`
under `ios/.renewal/`. This mode does not launch the apps.

The Pro must be awake and signed in to the macOS desktop with its Xcode account
configured. Use `--build-only` for offline package preparation.

Each invocation resolves the current tip of the branch in `ios/Renew.local.json`
on its configured GitHub repository. Build mode archives that exact commit,
fetching it when needed. The Pro can have local edits or another branch open.
The branch lookup and optional fetch use the Pro's existing proxy settings.
The lookup has a 20-second timeout and the fetch has a 120-second timeout.
No system or Git proxy configuration is changed. The copy uses a unique project
name to keep Xcode scripting results separate from open developer projects. It backs up only cached profiles
matching each configured team, bundle ID and device, removes those copies, waits for Xcode to finish preparing a freshly issued profile, and calls
Xcode's documented **Build** AppleScript interface in the original Wheel-only configuration. The configuration with WatchPointer uses a physical watch destination for both builds. This avoids Xcode 27's CLI
account lookup failure and reuse of a still-valid profile. Certificates, account
credentials, other apps' profiles and the original project are untouched.
A failed build restores the old cache. The three-app shortcut recovers interrupted profiles under the renewal lock. The original configuration stops after recovery for inspection. No automatic build retry occurs.

Create the git-ignored `ios/Renew.local.json` on the Pro:

```json
{
  "repository": "https://github.com/OWNER/REPOSITORY",
  "branch": "YOUR_BRANCH",
  "deviceUDID": "IPHONE_UDID",
  "watchDeviceUDID": "APPLE_WATCH_UDID",
  "bundleID": "YOUR_EXISTING_BUNDLE_ID",
  "teamID": "YOUR_EXISTING_TEAM_ID"
}
```

Obtain device identifiers with `xcrun devicectl list devices --json-output
/tmp/wheel-devices.json`; use the existing team and bundle ID from
`Signing.local.xcconfig`. An optional `baselineProfileExpires` ISO timestamp can
record the previous locally signed package's expiration. Neither this timestamp
nor a local build receipt proves what is currently installed on the phone.

In macOS Shortcuts, open **iPhone Renew**, add **Run Shell Script** with
zsh and administrator privileges off, then **Show Result** for the shell output:

```sh
wheel_output=$(/usr/bin/python3 '/ABSOLUTE/REPOSITORY/PATH/ios/renew_signing.py' --shortcut 2>&1)
wheel_status=$?
printf '%s\n' "$wheel_output"
if [ "$wheel_status" -ne 0 ]; then
  printf '\nRenewal was not completed (exit %s).\n' "$wheel_status"
fi
exit 0
```

The first run may ask to allow Shortcuts to control Xcode. Xcode must already
have the account and signing certificate configured. `--check` performs only
read-only GitHub and Mac readiness checks. `--renew` is a compatibility alias for
`--build-only`; neither installs anything.

A new issuance must have a verified code signature, the correct app, team and device, at least six days remaining, and a later expiration than the previous profile. The three-app shortcut can also reuse the newest matching profile with at least six days left when rebuilding changed sources. The result shows
each new expiration, the commit and the signed `.app` path. With a Watch configured, both embedded profiles must pass verification, including the Watch companion ID. The receipt records the embedded Watch app path. Omit `watchDeviceUDID` for iPhone-only renewal. Build-only mode leaves the packages ready for manual installation. Authentication failures still
require action in Xcode; failures are never reported as a completed renewal.

Logs, profile backups, build artifacts, personal settings and receipts remain
under git-ignored `ios/.renewal/`; the latest result is `last-build.json`.
This is an on-demand Pro shortcut, not a scheduled background service.
No Mini deployment or backend/Gateway restart is needed.

### iPhone remote trigger over Tailscale SSH

Use a dedicated iPhone Shortcuts SSH public key on the Pro. Add it to
`~/.ssh/authorized_keys` with the following forced command (substitute the
absolute repository path and public key):

```text
restrict,command="/bin/zsh \"/ABSOLUTE/REPOSITORY/PATH/ios/renew_signing_ssh.sh\"" ssh-ed25519 YOUR_PUBLIC_KEY
```

The dedicated entry accepts exactly `check` and `renew`; it rejects arbitrary
commands, arguments, shell expressions, terminals and forwarding. Never put a
private key, password, host address or personal signing configuration in Git.
In the iPhone **Run Script over SSH** action, select this key, the Pro's Tailscale
address, port 22, and the same macOS user. Use `check` first; use `renew` to
run the same paired update and show the result. Keep the
SSH action open until it finishes. A disconnected or failed action is not proof
of success: inspect the saved receipt before retrying. The existing renewal lock
prevents concurrent builds.

The SSH public key authorizes only this on-demand entry. Xcode may still need a
one-time macOS automation approval or account/keychain interaction on the Pro;
complete those locally before relying on remote renewal. The SSH trigger can reach the Pro over Tailscale. Installation also requires Xcode
to reach both registered devices. The paired installation receipt is recorded in
`ios/.renewal/last-install.json` only after both device checks succeed.

## 页面与操作

- **Portfolio**：点击净资产金额进入 Allocation，Performance 打开收益图，Initial margin 打开保证金详情；金额右侧的隐藏点击区展开／收起现金与流动性。股票／期权支持详情、平仓与适用的移仓流程。
- **Performance**：MTD／YTD／ALL（默认 YTD），Portfolio 始终显示，可选 Portfolio only、SPX、NDX 或 SPX + NDX（默认两项对比）；浮框随手指移动，停止操作 3 秒隐藏。图表保留 0% 线、日期及百分比刻度。Demo 显示需要真实后端历史的提示。
- **Trade**：CSP 在前、CC 在后；报价使用独立的股票批量读取与期权请求。mid 会随刷新更新，用户手动修改的限价和数量不会被行情覆盖。
- **Orders**：草稿与成交历史分开，外部订单只读；滑动展示操作按钮，不使用整段滑动直接执行。执行／撤单确认默认启用，可调整已有偏好。
- **Supercharts**：股票、期货及期权图表；标的搜索与跨端合约收藏、绘图、EMA／ATR／Bar Count／FVG、Previous values 和波动通道／极值仪表。图表交易能力以账户、合约和后端返回状态为准。
- **Settings**：连接、语言、主题与自定义颜色。Demo 操作仅在本地模拟；未确认的真实提交结果需要人工核实后解除锁定。

NVDA、QQQ 和 QQQM 使用青绿至杏色的流动渐变。SGOV 使用金色，TQQQ、QLD 和 UPRO 使用 Ben 签名色。普通标的名称使用默认文字颜色，分配圆环用静态色区分，现金为珊瑚红。VTI、SPY 和 VOO 保留各自的特殊样式，SGOV 继续排除在 Trade 候选之外。装饰动效遵循“减少动态效果”设置。

## 数据边界

界面名称使用 **NDX**（Nasdaq-100），不是旧文档中的 NQ100。JSON 接口仍使用 `nq100` 字段；后端优先采用 IBKR SPX／NDX 已收盘日线，原 FRED 历史保留作缺数回退，不混入纳斯达克综合指数。

- 持仓 `entry_fill_price` 来自后端可靠匹配的 `avg_fill_price`；无法确认时显示空值。它与 Trade 的当前 mid、委托限价及持仓成本不同。
- CC 数量扣除已有空头 CALL 和活动卖单占用；暂存不会提交 IB。
- 平仓需要精确合约、数量与账户校验。移仓暂存两个独立订单，不具备组合单的原子性。
- 保证金详情由手动触发的 IB what-if 返回，模拟关闭整笔精确持仓；结果不是可相加的保证金分摊。
- 收益历史按 Flex 每日 TWR 复利计算；SPX／NDX 优先使用 IBKR 日线收盘价。盘中 P&L 与延长曲线只是估算，见[收益数据说明](../docs/PERFORMANCE.md)。
- 已知提示在显示时按 App 语言翻译；错误码、诊断后缀和未知券商返回保留，避免丢失排错依据。

## 刷新与交互

Portfolio 与订单读取分别串行运行，正常目标间隔约两秒、失败退避；慢请求结束后才发起下一次，不补发积压轮询。账户汇总、隐藏页面和休市行情采用较低频率。

Trade 自动报价参考后端 NYSE 日历，处理假期、提前收盘和夏令时。休市保留已知报价并提示，仍支持手动刷新；市场状态不明时暂停自动报价。订单核对不依赖开盘状态。

到期日与行权价元数据缓存五分钟、按纽约日期过期，并合并相同未完成请求；价格、订单和可用覆盖数量不由该缓存提供。报价过期会限制暂存。

Performance 图表的浮框用二分查找定位历史日期；装饰动画限定刷新频率，并按可见性、标签页、后台和减少动态效果设置暂停。上述设计降低不必要工作，不是帧率或响应时间保证。

Supercharts 的行情通过 SSE／原生流桥接按 tick 更新，独立于列表轮询。每张绘图的主副图范围和显示周期分别设置，并在网页和 iPhone 间同步。比如在 1 小时图选中矩形，点 ⇄，选 **1h only**；选 **All intervals** 可恢复所有周期。手机需重新构建并安装 App 才能使用新版内置图表。

## 验证

```sh
# 从仓库根目录执行；用实际模拟器 ID 替换占位符
xcrun simctl list devices available
xcodebuild -project ios/Wheel.xcodeproj -scheme Wheel \
  -destination 'platform=iOS Simulator,id=SIMULATOR_ID' test
```

测试使用 mocked transport／Demo，覆盖数据有效性、过期报价、刷新退避、用户编辑保留、订单权限和不确定提交等路径。2026-10-01 本地开发版本通过 89 项模拟器回归；这个记录不代表任意 GitHub 提交都已通过同样检查。

安装新版本前先确保后端主机具备对应接口。模拟器测试不能代替真机的语言／主题、点击区域、无线安装、盘中行情与成交验收。推送代码不会自动部署后端主机，也不会自动更新手机。

### Stock sell timing

Long-stock close tickets support DAY, GTC (default), and OVT. OVT is stored as
`OVERNIGHT` and submitted through the TWS `OVERNIGHT` exchange with `DAY` validity;
it requires an eligible USD stock and the account's overnight permissions. Quotes
use the same overnight route and never fall back to a SMART portfolio price.
Option timing remains unchanged. Stock buying is outside this feature.

Update the backend together with the app before using DAY or OVT in live mode.
Startup migrates the orders table with a nullable `tif` column; existing close
orders retain GTC. The app blocks new timing choices when backend support is
missing. Broker preflight and covered-call share reservations still apply.
Future exchange schedule changes require a separate review; no calendar-triggered
order-rule change is built in.

### Working-order edits and Portfolio shortcuts

For an editable, unfilled option entry placed from Supercharts, you can change
the limit price or quantity in **Orders** without opening the contract chart.
If you change the price on the web while the iPhone editor is open, saving only
a DAY-to-GTC change on iPhone keeps the newer limit price.

Orders placed by Wheel can be amended after IB confirms Submitted/PreSubmitted:
total quantity (including fills), limit price, and DAY/GTC. CC opening quantity
and paired rollover quantity remain locked. Overnight route changes require a
separate cancellation and new ticket; an existing OVT order retains its route.
The backend rechecks account/client/order identity, fills, close capacity and
stock reserves, then modifies the existing IB order ID. An unconfirmed amendment
persists across restarts and blocks repeat amendments; broker confirmation is
required before local terms change. No automatic cancel/recreate or write retry.

Portfolio trailing swipe actions open Close for supported stock/option holdings
and Rollover for short options. Full-swipe execution is disabled. Existing
covered-call protections and ticket confirmation flows still apply.

### Stock report cost

Stock details show an optional **IBKR reported cost** snapshot from the configured
Flex query’s Open Positions summary (CSV POST or XML OpenPosition). Cost basis
divided by reported shares matches the official report; no historical premium or
dividend is subtracted again. Account, contract ID and currency must match the
live position. The report date and reported quantity remain visible because this
is not an intraday cost calculation. Live Gateway average cost, unrealized P&L
and close-ticket calculations retain their existing broker basis. Report loading
uses the performance background worker and private archive, without blocking on
a report download during portfolio requests. If the query omits Open Positions,
the optional section is unavailable.

### Refresh and recovery behavior

Portfolio and the Trade list keep their two-second cadence. Single-symbol Trade
and close-ticket quotes target one second, without overlapping a loop's requests.
Read failures retry after 1, 2, 4, 8, then 10 seconds; successful reads reset the
backoff. Trade rows have their own bounded backoff, and a valid stock quote can
wake a missing-underlying failure once per error streak. Missing portfolio option
metrics retry sooner; complete metrics retain their 15-second cadence (30 seconds
for frozen data). This never retries order submission, modification or cancellation.

Performance history is cached in memory for the current app session, by backend
and period, and cleared when connection context changes. Cached curves remain
visible during refresh. Canceled or superseded history tasks cannot publish into
a new period's state. Live P&L is cleared when its refresh context changes.

The portfolio/order status time represents a successful backend read, not an
exchange tick. The status explanation distinguishes backend access from quote
freshness, and order explanations distinguish drafts, working orders, uncertain
modifications, pending cancellations and fills. These descriptions do not change
broker execution rules or establish a fill independently of returned order data.

CSP details provide an on-demand initial-margin-change estimate through IB
what-if, for the exact standard USD put, quantity and limit price. The estimate
is separate from cash collateral, can be negative, and is invalidated when the
request context changes. The client requires an explicit estimated response,
matching terms, USD currency and a finite non-sentinel amount. Each request has
an independent identity so an old canceled request cannot clear a newer request's
loading state. No quote poll requests a what-if calculation automatically.

Daytime regression verification (2026-10-02): 96 iOS tests, 232 Python tests and
39 JavaScript tests passed. Added coverage for cancellation arriving during
amendment review, missing amendment acknowledgement after a partial fill, and
entry-margin response mismatches. Broker execution was mocked; this does not
constitute live-order validation or a long-duration phone battery measurement.

## 2026-10-05 图表同步验证

网页和 WKWebView 共同加载 `ChartAssets/chart-add-orders.js`，挂单加仓、取消和订单身份校验共用同一实现。原生加仓数量可直接输入，不再限制合计持仓；减仓仍需保留持仓。保留动态翻译键，清理无引用的旧翻译，并使用百分比 FormatStyle。项目没有 App Intents，关闭该项元数据提取，不关闭编译警告。

验证：后端 460 项、iOS 模拟器 121 项通过；移动触控加仓、20 手数量、取消、旧订单引用、明暗主题，以及网页提交/修改/撤销、OVT 500 股与未知请求恢复交互通过。干净模拟器构建及真机构建没有编译警告。以上订单测试使用模拟数据，不代表 IB 成交验收。

## Apple Watch companion

Wheel includes a read-only companion for watchOS 11 or later. Install the matching Wheel backend and iPhone build, then open Wheel on iPhone and select the account. With the paired iPhone nearby, open Wheel on the watch. The iPhone uses its usual private connection to the backend.

- **Quotes** pins VIX above QQQ, SPY, MES and MNQ. A timestamped one-minute index bar can supply VIX when an index quote is unavailable. Older samples show their own time. The footer shows the newest sample among rows with a price.
- **Holdings** places NetLiq inside a clockwise allocation ring ordered from largest to smallest positive asset. Tap a slice or its symbol to open details. Stock details show the IBKR-reported average cost and report date when available. The account mode appears beside the Quotes and Holdings tabs.
