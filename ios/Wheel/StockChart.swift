import SwiftUI
import WebKit

enum ChartHistoryBuffer {
    static func prepending(_ saved: [[String: Any]], to incoming: [[String: Any]]) -> [[String: Any]] {
        guard let first = incoming.first?["time"] as? Double else { return saved }
        var low = 0, high = saved.count
        while low < high {
            let middle = (low + high) / 2
            if (saved[middle]["time"] as? Double ?? first) < first { low = middle + 1 }
            else { high = middle }
        }
        return Array((Array(saved.prefix(low)) + incoming).suffix(20000))
    }
}

struct ChartPacketDelivery {
    private var sequence = 0
    private var streamKey = ""
    private var historyRevision = 0
    mutating func reset() { sequence = 0; streamKey = ""; historyRevision = 0 }
    mutating func outgoing(_ packet: [String: Any]) -> [String: Any] {
        var result = packet
        let revision = packet["history_revision"] as? Int ?? 0
        if let next = packet["sequence"] as? Int {
            let key = "\(packet["account_epoch"] ?? "")-\(packet["stream_id"] ?? "")-\(packet["con_id"] ?? "")-\(packet["generation"] ?? "")-\(packet["interval"] ?? "")-\(packet["session"] ?? "")"
            if key == streamKey && (next < sequence || (next == sequence && revision <= historyRevision)) { return [:] }
            if key == streamKey && next == sequence + 1 && revision == historyRevision,
               packet["mode"] as? String == "delta", let changed = packet["changed_bars"] as? [[String: Any]] {
                result["bars"] = changed
            } else { result["mode"] = "snapshot" }
            sequence = next; streamKey = key; historyRevision = revision
            result.removeValue(forKey: "changed_bars")
        } else { reset() }
        return result
    }
}

@MainActor enum RecentStockCharts {
    static var packets: [String: (Date, [String: Any])] = [:]
    static var lastSaved: [String: Date] = [:]
    static let diskKey = "recentStockChartHistoryV1"
    static func load(_ key: String) -> (Date, [String: Any])? {
        if let cached = packets[key], Date().timeIntervalSince(cached.0) < 86400 { return cached }
        guard let data = UserDefaults.standard.data(forKey: diskKey),
              let all = try? JSONSerialization.jsonObject(with: data) as? [String: [String: Any]],
              let record = all[key], let stamp = record["saved"] as? Double,
              Date().timeIntervalSince1970 - stamp < 86400,
              let packet = record["packet"] as? [String: Any] else { return nil }
        let cached = (Date(timeIntervalSince1970: stamp), packet)
        packets[key] = cached
        return cached
    }
    static func save(_ packet: [String: Any], key: String) {
        let bars = packet["bars"] as? [[String: Any]] ?? []
        guard !bars.isEmpty || !(packet["frames"] as? [String: Any] ?? [:]).isEmpty else { return }
        packets = packets.filter { Date().timeIntervalSince($0.value.0) < 86400 }
        if packets.count >= 12 && packets[key] == nil, let oldest = packets.min(by: { $0.value.0 < $1.value.0 }) { packets.removeValue(forKey: oldest.key) }
        // Keep the known bar deadline and clock anchor, never quote eligibility or stream state.
        var history = packet
        for field in ["bid", "ask", "quote_time", "quote_expires_at", "display_last", "last_tick", "received_at", "covered_call_capacity", "sequence", "mode", "changed_bars", "stream_id"] { history.removeValue(forKey: field) }
        history["chart_received_at"] = packet["chart_received_at"] ?? Date().timeIntervalSince1970
        history["status"] = "waiting"
        history["bars"] = Array(bars.suffix(2500))
        packets[key] = (.now, history)
        guard lastSaved[key].map({ Date().timeIntervalSince($0) >= 15 }) ?? true else { return }
        lastSaved[key] = .now
        let records = packets.mapValues { ["saved": $0.0.timeIntervalSince1970, "packet": $0.1] as [String: Any] }
        if let data = try? JSONSerialization.data(withJSONObject: records) { UserDefaults.standard.set(data, forKey: diskKey) }
    }
}

private struct PositionActionFlow: View {
    var color: Color
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        if isEnabled && !reduceMotion && scenePhase == .active {
            TimelineView(.animation(minimumInterval: 1.0 / 30)) { context in
                GeometryReader { geometry in
                    let phase = context.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 5) / 5
                    LinearGradient(stops: [
                        .init(color: .clear, location: 0.25),
                        .init(color: color.opacity(0.45), location: 0.48),
                        .init(color: color.mix(with: .white, by: 0.35), location: 0.50),
                        .init(color: color.opacity(0.45), location: 0.52),
                        .init(color: .clear, location: 0.75)
                    ], startPoint: .topLeading, endPoint: .bottomTrailing)
                    .frame(width: geometry.size.width * 0.6)
                    .offset(x: geometry.size.width * (-0.6 + phase * 2.2))
                    .opacity(0.45)
                }
            }
            .clipped().allowsHitTesting(false).accessibilityHidden(true)
        }
    }
}

private struct ChartPositionActionsLayout: Layout {
    private let spacing: CGFloat = 8

    private func widths(_ width: CGFloat) -> [CGFloat] {
        let available = max(0, width - 2 * spacing)
        let be = available / 3
        let adjustment = min(be, max(44, min(56, be * 0.6)))
        return [adjustment, available - be - adjustment, be]
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? 300
        let sizes = zip(subviews, widths(width)).map { view, width in
            view.sizeThatFits(ProposedViewSize(width: width, height: nil)).height
        }
        return CGSize(width: width, height: sizes.max() ?? 44)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        for (view, width) in zip(subviews, widths(bounds.width)) {
            view.place(at: CGPoint(x: x, y: bounds.minY), anchor: .topLeading,
                       proposal: ProposedViewSize(width: width, height: bounds.height))
            x += width + spacing
        }
    }
}

// Status text never participates in the chart's vertical sizing.
struct ChartStatusControl: View {
    var text: String
    var highlighted: Bool
    var hasNotice: Bool
    var open: () -> Void
    var body: some View {
        Button(action: open) {
            HStack(spacing: 5) {
                Text(verbatim: text).lineLimit(1).truncationMode(.tail)
                Image(systemName: hasNotice ? "exclamationmark.circle" : "info.circle")
                    .font(.caption2).fixedSize()
            }.font(.caption).foregroundStyle(highlighted ? .orange : .secondary)
                .frame(maxWidth: .infinity).frame(height: 32).contentShape(Rectangle())
        }.buttonStyle(.plain)
            .accessibilityLabel(Text("Chart status: \(text)"))
            .accessibilityHint("Open market data status and trading notices")
    }
}

struct ChartOrderProgressView: View {
    var state: [String: Any]
    @Environment(\.locale) private var locale
    private func label(_ key: String) -> String { localizedLabel(key, locale: locale) }
    private func number(_ data: [String: Any], _ key: String) -> String { (data[key] as? Double)?.formatted() ?? "—" }
    var body: some View {
        VStack(spacing: 3) {
            if let progress = state["close_progress"] as? [String: Any] {
                Text(verbatim: "\(label("Close")) · \(label("Filled")) \(number(progress, "filled"))/\(number(progress, "requested")) · \(label("Position")) \(number(progress, "remaining")) · \(label(progress["status"] as? String ?? "unknown"))")
            } else if let progress = state["adjustment"] as? [String: Any] {
                Text(verbatim: "\(label("Filled")) \(number(progress, "filled"))/\(number(progress, "requested")) · \(label("Awaiting fill")) \(number(progress, "pending")) · \(label("Remaining")) \(number(progress, "remaining"))")
            }
            if let protection = state["protection"] as? [String: Any], state["active"] as? Bool == true {
                if protection["status"] as? String == "not_requested" {
                    Text("No TP / SL set")
                } else {
                    Text(verbatim: "TP \(number(protection, "tp")) · SL \(number(protection, "sl"))")
                    if state["sync_error"] as? Bool == true {
                        Text(verbatim: label("unknown"))
                    } else if let status = protection["status"] as? String, !["covered", "tp_only", "sl_only"].contains(status) {
                        Text(verbatim: label(status))
                    }
                }
            }
        }.font(.caption).foregroundStyle(.secondary).multilineTextAlignment(.center)
            .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity)
    }
}

enum ChartHistoryPresentation {
    static func viewingInactiveDayOrder(_ state: [String: Any], tradingLocked: Bool, busy: Bool, pending: Bool) -> Bool {
        tradingLocked && !busy && !pending && state["inactive_day_history"] as? Bool == true
            && state["position"] as? Double == 0
            && (state["sync_error"] == nil || state["sync_error"] as? Bool == false)
    }
}

struct ChartTradingStatusSections: View {
    var text: String
    var state: [String: Any]
    var hasPreview: Bool
    var viewingHistory: Bool

    var body: some View {
        Section("Trading") {
            Text(verbatim: text)
            if !hasPreview && !viewingHistory { ChartOrderProgressView(state: state) }
        }
        if viewingHistory {
            Section("Order history") {
                Text("Previous DAY order · No current open orders or position")
            }
        }
    }
}

struct ChartBarCountInput: View {
    @Binding var value: Int
    @State private var draft = ""
    @FocusState private var focused: Bool
    private func finishEditing() {
        value = Int(draft).map { min(2000, max(50, $0)) } ?? value
        draft = String(value)
    }
    var body: some View {
        HStack {
            Text("Bars to render")
            Spacer()
            TextField("50–2000", text: $draft)
                .keyboardType(.numberPad).multilineTextAlignment(.trailing)
                .frame(width: 100).focused($focused)
                .accessibilityLabel("Bars to render")
        }
        .onAppear { draft = String(value) }
        .onChange(of: draft) { _, text in
            let digits = String(text.filter { $0.isASCII && $0.isNumber }.prefix(5))
            if digits != text { draft = digits }
            if let number = Int(digits), (50...2000).contains(number) { value = number }
        }
        .onChange(of: value) { _, number in if !focused { draft = String(number) } }
        .onChange(of: focused) { _, editing in if !editing { finishEditing() } }
        .onDisappear { finishEditing() }
        .toolbar {
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { finishEditing(); focused = false }
            }
        }
    }
}

struct PreviousValueRow: Codable, Equatable {
    var enabled = true
    var frame = 1440
    var source: String
    var color: String
    var style = "dotted"
    var width = 1
}
struct PreviousValuesSettings: Codable, Equatable {
    var enabled = true
    var display = "Today"
    var baseChart = true
    var lineDraw = true
    var rows = [PreviousValueRow(source: "close", color: "#434651"), PreviousValueRow(source: "high", color: "#F23645"), PreviousValueRow(source: "low", color: "#089981")]
}

struct FVGSettings: Codable, Equatable {
    var enabled = true
    var confirmed = true
    var shrink = true
    var maxCount = 8
    var minTicks = 2
    var atrFactor = 0.05
    var bullColor = "#f5a623"
    var bearColor = "#4b8cff"
    var bullOpacity = 22.0
    var bearOpacity = 20.0
}

struct IndicatorTemplate: Codable, Identifiable {
    var id = UUID()
    var name: String
    var settings: IndicatorSettingsSnapshot
}

struct IndicatorSettingsSnapshot: Codable, Equatable {
    var timeframeVisibilityJSON: String? = nil
    var volatilityJSON: String? = nil
    var fvg: FVGSettings? = nil
    var previousValues: PreviousValuesSettings? = nil
    var showEMA: Bool
    var emaLength: Int
    var emaSource: String
    var emaOffset: Int
    var emaFrame: Int
    var emaDynamic: Bool
    var emaColor: String
    var emaWidth: Int
    var emaStyle: Int
    var extraEMAJSON: String
    var showATR: Bool
    var atrLength: Int
    var showBarCount: Bool
    var barCountFrame: Int
    var barCountSize: String
    var barCountColor: String
    var barCountOpacity: Double
    var barCountLimit: Bool
    var barCountBars: Int
    var indicatorVisible: Bool
}

struct ExtraEMA: Codable {
    var enabled = true
    var timeframe: Int
    var length = 20
    var source = "close"
    var offset = 0
    var color: String
    var width = 1
    var style = 0
    var stepped = false
    static let defaults = [ExtraEMA(timeframe: 15, color: "#d1c4e9"), ExtraEMA(timeframe: 60, color: "#8d8da0", stepped: true)]
}

enum ChartHoldingOverlay {
    static func rows(positions: [Position], conID: Int?, symbol: String, type: String, chinese: Bool) -> [[String: Any]] {
        guard let conID, conID > 0 else { return [] }
        let underlyingSymbol = positions.first { $0.con_id == conID && $0.security_type == type }?.symbol ?? symbol
        return positions.compactMap { holding in
            guard holding.position.isFinite, holding.position != 0, let id = holding.con_id, id > 0 else { return nil }
            let exact = id == conID && holding.security_type == type
            let strike = type == "STK" && holding.security_type == "OPT" && holding.symbol.uppercased() == underlyingSymbol.uppercased()
            guard exact || strike else { return nil }
            let size = holding.position.formatted(.number.grouping(.never).precision(.fractionLength(0...8)))
            var price: Double?
            var caption: String
            if strike {
                price = holding.strike
                let option = ["CALL", "C"].contains(holding.option_type?.uppercased() ?? "") ? "C" : "P"
                let strikeText = holding.strike?.formatted(.number.grouping(.never).precision(.fractionLength(0...4))) ?? "—"
                let fill = holding.entry_fill_price.flatMap { $0.isFinite && $0 > 0 ? String(format: "%.2f", $0) : nil } ?? "—"
                caption = "\(size) \(strikeText)\(option)@\(fill)"

            } else {
                // A confirmed fill is already in chart units. Broker cost is
                // per share for equities and per contract for derivatives.
                var brokerCost = false
                if holding.security_type == "STK" {
                    if let report = holding.reported_cost, report.quantity.isFinite,
                       abs(report.quantity - holding.position) < 0.000001, report.average.isFinite, report.average > 0 {
                        price = report.average
                    } else if let fill = holding.entry_fill_price, fill.isFinite, fill > 0 {
                        price = fill
                    } else if holding.reported_cost == nil, let cost = holding.avg_cost, cost.isFinite, cost > 0 {
                        price = cost
                        brokerCost = true
                    }
                } else {
                    price = holding.optionAveragePrice
                    brokerCost = holding.optionAverageUsesBrokerCost
                }
                caption = "\(size) · " + (brokerCost ? (chinese ? "IB均价*" : "IB Avg*") : (chinese ? "成交均价" : "Avg"))
            }
            if let value = price, !value.isFinite || value <= 0 { price = nil }
            if strike && price == nil { return nil }
            if price == nil { caption += " —" }
            return ["id": "\(strike ? "strike" : "holding")-\(id)", "price": price as Any? ?? NSNull(), "title": caption,
                    "kind": strike ? "strike" : "holding", "side": holding.position > 0 ? 1 : -1,
                    "holding_contract": id, "holding_quantity": holding.position,
                    "pnl": holding.unrealized_pnl.flatMap { $0.isFinite ? $0 : nil } as Any? ?? NSNull(),
                    "basis": holding.avg_cost.flatMap { cost -> Double? in
                        let basis = abs(cost * holding.position)
                        return basis.isFinite && basis > 0 ? basis : nil
                    } as Any? ?? NSNull(),
                    "marketPrice": holding.market_price.flatMap { $0.isFinite ? $0 : nil } as Any? ?? NSNull()]
        }
    }
}

enum ChartEntryReference {
    case draft(String)
    case broker(Double)

    func text(brokerActive: Bool) -> String {
        switch self {
        case .draft(let value): return value
        case .broker(let price): return brokerActive ? String(price) : "0"
        }
    }

    mutating func updateFromChart(_ price: Double) {
        // WebKit also echoes tick rounding for broker prices. Only a draft can be edited here.
        guard case .draft(let value) = self, (Double(value) ?? 0) > 0 else { return }
        self = .draft(String(price))
    }
}

struct StockChartView: View {
    let position: Position
    var resumeLast = false
    @State private var initialized = false
    private var recentChartKey: String { "lastViewedChartV1-\(store.demo)-\(store.address)" }
    private func rememberChart() {
        guard initialized, let instrument = currentInstrument else { return }
        let contract = selectedContract.merging(instrument.contract) { _, current in current }
        let record: [String: Any] = ["contract": contract, "interval": interval, "session": session]
        if let data = try? JSONSerialization.data(withJSONObject: record) {
            UserDefaults.standard.set(data, forKey: recentChartKey)
        }
    }
    @State private var accountExecutions: [[String: Any]] = []
    @State private var executionCID: Int?
    @State private var paperState: [String: Any] = [:]
    private var tradeSounds: ChartTradeSounds { .shared }
    @AppStorage("wheel.native.sounds") private var tradingSoundsEnabled = true
    @State private var completedPaperOrders: Set<String> = []
    @State private var showQuantityEditor = false
    @State private var quantityDraft = "1"
    @State private var editSnapshot: [[String: Any]] = []
    @State private var editOriginal: [String: Any]?
    @State private var editOrderRef = ""
    @State private var editTIF = "DAY"
    @State private var previewTIF = "DAY"
    @State private var editingExistingOrder = false
    @State private var editAllowedTIFs = ["DAY", "GTC"]
    @State private var confirmRemoveProtection = false
    private var removingProtection: Bool { editTIF == "OVERNIGHT" && (!editingExistingOrder || paperState["mode"] as? String != "overnight_entry") }
    @State private var editPrice = ""
    private var entryEditable: Bool { paperState["entry_editable"] as? Bool == true && paperEnabled }
    private func beginOrderEdit() {
        quantityDraft = String(Int(paperState["quantity"] as? Double ?? (paperState["orders"] as? [[String: Any]])?.first(where: { $0["role"] as? String == "entry" })?["quantity"] as? Double ?? validQuantity))
        editSnapshot = paperState["edit_snapshot"] as? [[String: Any]] ?? []
        editOrderRef = paperState["order_ref"] as? String ?? ""
        editOriginal = paperState["original_entry"] as? [String: Any]
        editTIF = (editOriginal?["expected"] as? [String: Any])?["tif"] as? String ?? paperState["tif"] as? String ?? "DAY"
        confirmRemoveProtection = false
        editPrice = String(paperState["entry"] as? Double ?? validEntry)
    }
    private var liveInitialScope: Bool { paperState["live_initial_scope"] as? Bool == true }
    private var liveOptionsScope: Bool { paperState["live_chart_scope"] as? Bool == true || paperState["live_options_scope"] as? Bool == true || liveInitialScope }
    private var quantityLimit: Int { TradeRules.chartQuantityLimit(securityType: chartType, state: paperState) }
    private var validQuantityDraft: Int? {
        guard let value = Int(quantityDraft), (1...quantityLimit).contains(value) else { return nil }
        return value
    }
    @State private var selectedOrderGroup = ""
    private func selectOrderGroup(_ id: String) {
        guard !paperBusy, !store.trading.busy else { return }
        readyPriceRequest = nil
        joinReview = nil
        draftSize = PhoneOrderQuantity()
        previewTIF = "DAY"; entryType = "LMT"
        selectedOrderGroup = id; paperState = [:]; paperReceived = nil
        entry = "0"; beApplied = false; paperMessage = nil
        showAdjustment = false; showPositionProtection = false; showQuantityEditor = false
    }
    @State private var readyPriceRequest: (group: String, id: String)?
    private func newIndependentOrder(previewDirection: Int? = nil, priceRequest: String? = nil) {
        guard !tradingLocked, !paperBusy, !store.trading.busy, store.chartTradingAvailable, let cid = chartID else { return }
        let draft = paperState["flat_draft"] as? [String: String]
        let id = draft?["group_id"].flatMap { $0.isEmpty ? nil : $0 } ?? UUID().uuidString.lowercased()
        guard paperState["known"] as? Bool == false else { selectOrderGroup(id); return }
        guard let received = paperReceived, (0..<3).contains(Date().timeIntervalSince(received)),
              let epoch = store.trading.accountEpoch, !epoch.isEmpty,
              !store.trading.paperPending(base: store.address, conID: cid, groupID: selectedOrderGroup) else {
            paperMessage = "Wait for current account and order status before starting a new group."
            return
        }
        let body: [String: Any]
        do { body = try TradeRules.flatHistoryRecoveryRequest(state: paperState, groupID: id) }
        catch { paperMessage = connectionMessage(error); return }
        if store.trading.paperPending(base: store.address, conID: cid, groupID: id) {
            selectOrderGroup(id)
            return
        }
        let base = store.address, original = selectedOrderGroup, sourceContext = context
        paperBusy = true
        paperMessage = "Checking broker positions and open orders before starting a new group…"
        Task {
            defer { paperBusy = false }
            guard !tradingLocked, chartID == cid, selectedOrderGroup == original,
                  store.address == base, store.trading.accountEpoch == epoch else { return }
            do {
                let result = try await store.trading.paperChartWrite(base: base, conID: cid, body: body, expectedEpoch: epoch)
                guard chartID == cid, selectedOrderGroup == original, store.address == base,
                      store.trading.accountEpoch == epoch else { return }
                if result["success"] as? Bool == true || store.trading.paperPending(base: base, conID: cid, groupID: id) {
                    paperBusy = false; selectOrderGroup(id)
                    if result["success"] as? Bool == true, (previewDirection != nil || priceRequest != nil), !tradingLocked, sourceContext == context,
                       let draft = result["state"] as? [String: Any], draft["group_id"] as? String == id,
                       draft["known"] as? Bool == true, draft["active"] as? Bool == false,
                       draft["enabled"] as? Bool == true, draft["sync_error"] == nil {
                        applyPaperState(draft)
                        if let priceRequest { readyPriceRequest = (id, priceRequest) }
                        if let previewDirection { makePreview(side: previewDirection) }
                    }
                }
                paperMessage = result["message"] as? String
            } catch {
                guard chartID == cid, selectedOrderGroup == original, store.address == base,
                      store.trading.accountEpoch == epoch else { return }
                if store.trading.paperPending(base: base, conID: cid, groupID: id) {
                    paperBusy = false; selectOrderGroup(id)
                }
                paperMessage = connectionMessage(error) + " · No trading order was sent."
            }
        }
    }
    @State private var paperReceived: Date?
    @State private var paperBusy = false
    @State private var submitRevision = 0
    @State private var joinSubmissionGate = ChartJoinGate()
    @State private var quoteStatusMessage = ""
    @State private var quoteStatusCID: Int?
    @State private var chartValidationMessage = ""
    @State private var chartValidationCID: Int?
    @State private var tradingLocked = true
    @State private var paperMessage: String?
    @State private var pendingActionLabel = ""
    @State private var protectionCancelRef: String?
    @State private var protectionCancelCID: Int?
    @State private var protectionCancelRole: String?
    @State private var showPositionProtection = false
    @State private var positionProtectionState: [String: Any] = [:]
    @State private var positionProtectionCID: Int?
    @AppStorage("chartProtectionOptionsV14") private var protectionOptions = "{}"
    private func migrateProtectionDefaults() {
        guard var options = try? JSONDecoder().decode([String: String].self, from: Data(protectionOptions.utf8)) else { return }
        let original = options
        var migrated: [String] = []
        for type in ["STK", "OPT", "FUT"] {
            if PhoneOrderTemplate.migrate(type, tp: distanceBinding(type, tp: true).wrappedValue,
                                          sl: distanceBinding(type, tp: false).wrappedValue, options: &options) {
                migrated.append(type)
            }
        }
        guard original != options, let data = try? JSONEncoder().encode(options) else { return }
        protectionOptions = String(decoding: data, as: UTF8.self)
        for type in migrated {
            distanceBinding(type, tp: true).wrappedValue = PhoneOrderTemplate.amount
            distanceBinding(type, tp: false).wrappedValue = PhoneOrderTemplate.amount
        }
        if !migrated.isEmpty { templateRevision += 1 }
    }
    private func protectionOption(_ type: String, _ key: String) -> String? {
        let fallback: String? = ["STK", "OPT"].contains(type) && ["tp", "sl"].contains(key) ? "off" : nil
        guard let data = protectionOptions.data(using: .utf8), let values = try? JSONDecoder().decode([String: String].self, from: data) else { return fallback }
        return values[type + key] ?? fallback
    }
    private func saveProtectionOption(_ type: String, _ key: String, _ value: String) {
        var values = (try? JSONDecoder().decode([String: String].self, from: Data(protectionOptions.utf8))) ?? [:]
        values[type + key] = value
        if let data = try? JSONEncoder().encode(values), let text = String(data: data, encoding: .utf8) { protectionOptions = text }
    }
    private func bracketEnabled(_ type: String) -> Bool {
        protectionOption(type, "bracket") == "on" || (protectionOption(type, "bracket") == nil && type == "FUT")
    }
    private func bracketToggle(_ type: String) -> Binding<Bool> {
        Binding(get: { bracketEnabled(type) }, set: { enabled in
            saveProtectionOption(type, "bracket", enabled ? "on" : "off")
            if enabled && protectionOption(type, "tp") == "off" && protectionOption(type, "sl") == "off" {
                saveProtectionOption(type, "tp", "on"); saveProtectionOption(type, "sl", "on")
            }
            templateRevision += 1
        })
    }
    private func protectionToggle(_ type: String, _ role: String) -> Binding<Bool> {
        Binding(get: { protectionOption(type, role) != "off" }, set: { saveProtectionOption(type, role, $0 ? "on" : "off"); templateRevision += 1 })
    }
    private func protectionMode(_ type: String, tp: Bool = true) -> Binding<String> {
        let key = tp ? "mode" : "slMode"
        return Binding(get: { protectionOption(type, key) ?? "distance" }, set: { value in
            saveProtectionOption(type, key, value)
            distanceBinding(type, tp: tp).wrappedValue = value == "profit" ? PhoneOrderTemplate.amount : value == "percent" ? (tp ? "75" : "10") : value == "price" ? String(max(validEntry, 0.01)) : (type == "FUT" ? (tp ? "2" : "1") : (tp ? "0.2" : "0.1"))
            templateRevision += 1
        })
    }
    private var hasOrderPreview: Bool { paperReceived != nil && paperState["known"] as? Bool == true && paperState["sync_error"] as? Bool != true && !paperActive && validEntry > 0 && validQuantity > 0 }
    private var canRecoverPriceEntry: Bool {
        paperState["can_preview_new_entry"] as? Bool == true && store.chartTradingAvailable && !store.trading.busy
            && paperState["sync_error"] as? Bool != true && Date().timeIntervalSince(paperReceived ?? .distantPast) < 3
            && !store.trading.paperPending(base: store.address, conID: chartID ?? 0, groupID: selectedOrderGroup)
    }
    private var paperEnabled: Bool { !store.trading.paperPending(base: store.address, conID: chartID ?? 0, groupID: selectedOrderGroup) && !store.trading.busy && Date().timeIntervalSince(paperReceived ?? .distantPast) < 3 && store.chartTradingAvailable && paperState["sync_error"] as? Bool != true && paperState["known"] as? Bool != false && paperState["enabled"] as? Bool == true }
    private var paperActive: Bool { paperState["active"] as? Bool == true }
    private var tradingAccountLabel: String { paperState["account_mode"] as? String == "live" ? "Live" : "Paper" }
    private func applyPaperState(_ state: [String: Any]) {
        paperState = state
        if let original = state["original_entry"] as? [String: Any], let terms = original["expected"] as? [String: Any],
           let tif = terms["tif"] as? String { paperState["tif"] = tif }
        if liveInitialScope { entryType = "LMT" }
        paperReceived = .now
        if let message = paperMessage, !message.contains("Confirming order outcome"),
           message.contains("IB requests are busy") || message.contains("Request expired before execution") { paperMessage = nil }
        if state["active"] as? Bool == true {
            if let type = state["entry_type"] as? String { entryType = type }
            if let tif = paperState["tif"] as? String { previewTIF = tif }
        }
        if state["active"] as? Bool == true, let price = state["entry"] as? Double, price > 0 { entryReference = .broker(price) }
        if let completion = ChartOrderCompletion.key(state) {
            let identity = "\(store.address)-\(chartID ?? 0)-\(completion)"
            if completedPaperOrders.insert(identity).inserted {
                entry = "0"; beApplied = false; draftSize = PhoneOrderQuantity()
                previewTIF = "DAY"; entryType = "LMT"; joinReview = nil
            }
        }
    }
    private func confirmPositionReview(_ review: PositionReview) {
        guard !tradingLocked, chartID == review.cid, store.address == review.base,
              selectedOrderGroup == review.group, store.trading.accountEpoch == review.epoch,
              paperState["order_ref"] as? String == review.ref,
              (paperState["position"] as? Double ?? 0) == review.position else { return }
        var intent: [String: Any] = ["expected_ref": review.ref, "expected_position": review.position, "chart_confirmed": true]
        if review.kind != .close {
            let snapshot = paperState["edit_snapshot"] as? [[String: Any]] ?? []
            guard (snapshot as NSArray).isEqual(to: review.snapshot) else { paperMessage = "Order changed. Review it again."; return }
            intent["expected_snapshot"] = review.snapshot
            if review.kind == .cancelEntry {
                guard entryEditable, review.position == 0 else { return }
                intent["action"] = "edit_entry"; intent["cancel"] = true
            } else {
                if review.createsOptionStop {
                    guard chartType == "OPT", packet["security_type"] as? String == "OPT",
                          review.cost == paperState["entry"] as? Double, !TradeRules.hasOptionExit(paperState) else {
                        paperMessage = "Order changed. Review it again."; return
                    }
                }
                intent["action"] = "be"; intent["reviewed_be_price"] = review.price
            }
            paperAction(intent); return
        }
        guard !review.optionMid || (chartType == "OPT" && packet["security_type"] as? String == "OPT") else { return }
        intent["action"] = "close"
        do {
            let fresh = try TradeRules.liveChartManagementRequest(intent, state: paperState, packet: packet, conID: review.cid,
                epoch: review.epoch, received: received, terminalChart: true)
            guard fresh["exit_price"] as? Double == review.price else { paperMessage = "Close quote changed. Review the new price."; return }
            paperAction(fresh)
        } catch { paperMessage = connectionMessage(error) }
    }
    private func paperAction(_ incoming: [String: Any]) {
        var body = incoming
        if let group = body.removeValue(forKey: "price_draft_group") as? String {
            guard !group.isEmpty, group == selectedOrderGroup,
                  body.removeValue(forKey: "price_draft_epoch") as? String == store.trading.accountEpoch else { return }
        }
        let readOnlyActions = ["quoteStatus", "chartValidation", "indicatorSettings", "indicatorToggle", "indicatorCollapse"]
        guard !tradingLocked || readOnlyActions.contains(body["action"] as? String ?? "") else { return }
        if body["action"] as? String == "quoteStatus" {
            guard body["con_id"] as? Int == chartID else { return }
            quoteStatusCID = chartID
            quoteStatusMessage = body["message"] as? String ?? ""
            return
        }
        if body["action"] as? String == "chartValidation" {
            guard body["con_id"] as? Int == chartID else { return }
            chartValidationCID = chartID
            chartValidationMessage = body["message"] as? String ?? ""
            return
        }
        if body["action"] as? String == "submitBlocked" { paperMessage = "Trading unavailable; waiting for order status"; return }
        if body["action"] as? String == "be" { body["manual_stop_quantity"] = true }
        if body["action"] as? String == "cancelProtectionPreview", body["chart_confirmed"] as? Bool == true {
            guard body["con_id"] as? Int == chartID, body["expected_ref"] as? String == paperState["order_ref"] as? String else { return }
            body["action"] = "cancel_protection"; body["confirm_remove_protection"] = true
        }
        if body["action"] as? String == "cancelProtectionPreview" {
            protectionCancelRef = body["expected_ref"] as? String
            protectionCancelCID = chartID
            protectionCancelRole = body["role"] as? String
            return
        }
        if body["action"] as? String == "close", paperState["closing"] as? Bool == true { return }
        if body["action"] as? String == "close", body["exit_price"] == nil {
            if let source = body["con_id"] as? Int, source != chartID { return }
            if let ref = body["expected_ref"] as? String, ref != paperState["order_ref"] as? String { return }
            if let wanted = body["expected_position"] as? Double, wanted != paperState["position"] as? Double { return }
            let original = body
            body = TradeRules.chartCloseRequest(paperState); body["con_id"] = chartID
            for key in ["source", "chart_confirmed"] { body[key] = original[key] }
        }
        if body["action"] as? String == "indicatorSettings" { showIndicatorSettings = true; return }
        if body["action"] as? String == "indicatorToggle" { indicatorVisible.toggle(); return }
        if body["action"] as? String == "indicatorCollapse", let collapsed = body["collapsed"] as? Bool { indicatorCollapsed = collapsed; return }
        if body["action"] as? String == "recoverPriceEntry" {
            guard paperState["can_preview_new_entry"] as? Bool == true, body["con_id"] as? Int == chartID,
                  body["epoch"] as? String == store.trading.accountEpoch, body["group_id"] as? String == selectedOrderGroup,
                  body["expected_ref"] as? String == paperState["order_ref"] as? String,
                  let id = body["id"] as? String, id.count == 32 else { return }
            newIndependentOrder(priceRequest: id)
            return
        }
        if body["action"] as? String == "previewOrder" {
            guard !paperActive, !paperBusy, body["con_id"] as? Int == chartID,
                  let price = body["entry"] as? Double, price > 0,
                  let type = body["entry_type"] as? String, ["LMT", "STP"].contains(type) else { return }
            guard previewTIF != "OVERNIGHT" || type == "LMT" else { paperMessage = "OVT supports limit orders only; STP is unavailable"; return }
            if let raw = body["quantity"] {
                guard let value = raw as? Int, (1...quantityLimit).contains(value) else { return }
                quantity = String(value)
            }
            entry = String(price); entryType = type
            if let side = body["side"] as? Int, side == 1 || side == -1 { previewSide = side; previewRevision += 1 }
            return
        }
        if body["action"] as? String == "setQuantity" {
            guard !paperActive, !paperBusy, body["con_id"] as? Int == chartID,
                  let value = body["quantity"] as? Int, (1...quantityLimit).contains(value) else { return }
            quantity = String(value); return
        }
        if ["editQuantity", "editOrderSettings"].contains(body["action"] as? String ?? "") {
            guard !paperBusy, !paperActive || entryEditable, body["con_id"] as? Int == chartID else { return }
            editingExistingOrder = paperActive
            editAllowedTIFs = paperActive ? (paperState["allowed_tifs"] as? [String] ?? ["DAY", "GTC"]) : TradeRules.chartTIFs(securityType: chartType, currency: packet["currency"] as? String ?? "", side: body["side"] as? Int ?? 0, entryType: entryType)
            if editingExistingOrder { beginOrderEdit() } else { quantityDraft = quantity; editPrice = entry; editTIF = editAllowedTIFs.contains(previewTIF) ? previewTIF : "DAY"; confirmRemoveProtection = false }
            showQuantityEditor = true; return
        }
        if body["action"] as? String == "submit", body["source"] as? String == "join" {
            guard let revision = body["join_revision"] as? Int, revision == joinRevision,
                  joinSubmissionGate.accept(revision) else { return }
            let review = joinReview
            joinReview = nil
            // Release WebKit's submit latch even if the reviewed quote expired.
            submitRevision += 1
            let quote = chartType == "OPT" ? joinMidPrice : joinPrice(joinSide == 1 ? "bid" : "ask")
            guard let review, let joinIssuedAt, (0..<3).contains(Date().timeIntervalSince(joinIssuedAt)),
                  review == currentJoinReview(side: joinSide, price: validEntry),
                  review.matches(body, conID: chartID, quote: quote),
                  entryType == "LMT", chartType != "OPT" || previewSide == joinSide else {
                paperMessage = chartType == "OPT" ? "Quote or direction changed. Review and click Join Mid again." : "Quote or order changed. Review Join again."
                return
            }
        }
        guard !paperBusy, paperEnabled, let cid = chartID else { return }
        if let source = body["con_id"] as? Int, source != cid { return }
        if body["action"] as? String == "submit" {
            guard !paperActive, let size = body["quantity"] as? Double, size.isFinite, size.rounded(.towardZero) == size, size >= 1, size <= Double(quantityLimit) else { return }
            if paperState["live_initial_scope"] as? Bool == true || !bracketEnabled(chartType) {
                body.removeValue(forKey: "tp"); body.removeValue(forKey: "sl")
            } else if body["tp"] == nil && body["sl"] == nil {
                paperMessage = "Enable TP or SL for Bracket"
                return
            }
            if let type = body["entry_type"] as? String, ["LMT", "STP"].contains(type) { entryType = type }
            if let price = body["entry"] as? Double { entry = String(price) }
        }
        if chartType == "OPT",
           (body["action"] as? String == "close" && body["exit_price"] == nil) || (body["action"] as? String == "be" && createsOptionStop),
           packet["security_type"] as? String != "OPT" {
            paperMessage = "Wait for a fresh quote for this account and contract."; return
        }
        do { body = try TradeRules.liveChartManagementRequest(body, state: paperState, packet: packet, conID: cid, epoch: store.trading.accountEpoch, received: received, terminalChart: true) }
        catch { paperMessage = connectionMessage(error); return }
        if incoming["exit_price"] == nil, body["action"] as? String == "close", !oneClickTrading, body["chart_confirmed"] as? Bool != true,
           let price = body["exit_price"] as? Double, let position = body["expected_position"] as? Double,
           let ref = body["expected_ref"] as? String, let epoch = store.trading.accountEpoch {
            positionReview = PositionReview(optionMid: chartType == "OPT", kind: .close, base: store.address, epoch: epoch, group: selectedOrderGroup, ref: ref,
                                      symbol: chartSymbol, cid: cid, position: position, price: price)
            return
        }
        if !oneClickTrading, body["chart_confirmed"] as? Bool != true,
           let ref = body["expected_ref"] as? String, let epoch = store.trading.accountEpoch {
            let be = body["action"] as? String == "be"
            let cancelFromClose = incoming["action"] as? String == "close" && body["cancel"] as? Bool == true
            if be || cancelFromClose {
                let snapshot = paperState["edit_snapshot"] as? [[String: Any]] ?? []
                let position = paperState["position"] as? Double ?? 0
                let createStop = be && createsOptionStop
                let cost = paperState["entry"] as? Double
                let price = createStop ? body["reviewed_be_price"] as? Double : be
                    ? ChartProtectionMath.breakEven(entry: cost ?? 0, position: position, rules: packet["price_rules"] as? [[String: Any]] ?? [])
                    : cost
                guard let price else { paperMessage = "Waiting for the order price and contract increment."; return }
                positionReview = PositionReview(createsOptionStop: createStop, cost: cost,
                    kind: be ? .breakEven : .cancelEntry, snapshot: snapshot,
                    base: store.address, epoch: epoch, group: selectedOrderGroup, ref: ref, symbol: chartSymbol,
                    cid: cid, position: position, price: price)
                return
            }
        }
        if body["action"] as? String == "edit_entry", body["cancel"] as? Bool != true,
           body["tif"] as? String != "OVERNIGHT",
           let original = (body.removeValue(forKey: "original_entry") ?? paperState["original_entry"]) as? [String: Any],
           let expected = original["expected"] as? [String: Any] {
            body["action"] = "amend_original_entry"
            for key in ["order_id", "client_id", "perm_id", "expected"] { body[key] = original[key] }
            for key in ["quantity", "price", "tif"] where body[key] == nil { body[key] = expected[key] }
        }
        body["group_id"] = selectedOrderGroup
        let requestGroup = selectedOrderGroup
        let requestEpoch = store.trading.accountEpoch
        let requestBase = store.address
        let requestTIF = previewTIF
        pendingActionLabel = body["cancel"] as? Bool == true ? "Canceling order…" : body["action"] as? String == "submit" ? "Submitting order…" : body["action"] as? String == "close" ? "Closing position…" : "Updating order…"
        paperMessage = nil
        paperBusy = true
        Task {
            defer { paperBusy = false; submitRevision += 1 }
            do {
                var request = body
                if body["action"] as? String == "submit" {
                    request["tif"] = requestTIF
                    if requestTIF == "OVERNIGHT" {
                        guard TradeRules.chartTIFs(securityType: chartType, currency: packet["currency"] as? String ?? "", side: body["side"] as? Int ?? 0, entryType: body["entry_type"] as? String ?? "").contains("OVERNIGHT") else { paperMessage = "OVT requires a USD stock limit entry"; return }
                        request["mode"] = "overnight_entry"; request.removeValue(forKey: "tp"); request.removeValue(forKey: "sl")
                    }
                }
                guard !tradingLocked, chartID == cid, selectedOrderGroup == requestGroup,
                      store.address == requestBase, store.trading.accountEpoch == requestEpoch else { return }
                let result = try await store.trading.paperChartWrite(base: requestBase, conID: cid, body: request, expectedEpoch: requestEpoch)
                guard chartID == cid, selectedOrderGroup == requestGroup,
                      store.address == requestBase, store.trading.accountEpoch == requestEpoch else { return }
                paperMessage = result["message"] as? String
                if let state = result["state"] as? [String: Any] { applyPaperState(state) }
                Task { await store.refreshOrders() }
            } catch {
                guard chartID == cid, selectedOrderGroup == requestGroup,
                      store.address == requestBase, store.trading.accountEpoch == requestEpoch else { return }
                paperMessage = connectionMessage(error) + ((error as? BackendHTTPError)?.confirmedRejection == true ? "" : " · Confirming order outcome; do not resubmit")
            }
        }
    }
    @State private var selectedContract: [String: Any] = [:]
    @State private var showSymbols = false
    private var chartID: Int? { selectedContract["con_id"] as? Int ?? position.con_id }
    private var chartSymbol: String { currentInstrument?.displayLabel ?? position.chartLabel }
    private var chartType: String { selectedContract["security_type"] as? String ?? position.security_type }
    private func dailyChangeColor(_ value: Double?) -> Color {
        guard let value, value != 0 else { return .secondary }
        // Same signed colors as the web header; no uptick/downtick flashing.
        let rgb: (Double, Double, Double) = value > 0
            ? (colors == .dark ? (102, 197, 163) : (20, 125, 89))
            : (colors == .dark ? (239, 144, 144) : (183, 53, 68))
        return Color(red: rgb.0 / 255, green: rgb.1 / 255, blue: rgb.2 / 255)
    }
    private var currentInstrument: ChartInstrument? {
        var contract = selectedContract
        if contract.isEmpty {
            guard let cid = position.con_id else { return nil }
            contract = ["con_id": cid, "local_symbol": position.chartContractSymbol,
                        "security_type": position.security_type, "symbol": position.symbol,
                        "expiration": position.expiration ?? "", "right": position.option_type ?? ""]
            if let strike = position.strike { contract["strike"] = strike }
        }
        if let cid = chartID, packet["con_id"] as? Int == cid,
           packet["security_type"] as? String == chartType, let underlying = packet["symbol"] as? String, !underlying.isEmpty {
            contract["symbol"] = underlying
        }
        return ChartInstrument(contract)
    }
    @Environment(WheelStore.self) private var store
    @Environment(\.scenePhase) private var phase
    @Environment(\.colorScheme) private var colors
    @Environment(\.locale) private var locale
    @State private var interval = 5
    @State private var fullScreen = false
    @State private var tradingPanelCollapsed = true
    @AppStorage("chartOneMinuteShortcutAdded") private var oneMinuteShortcutAdded = false
    @AppStorage("chartFavoriteIntervals") private var favoriteIntervals = "1,3,5,10,15,60,480,1440,10080,43200"
    @State private var showIntervals = false
    private let intervals = [1, 3, 5, 10, 15, 60, 480, 1440, 10080, 43200]
    private var favorites: Set<Int> { Set(favoriteIntervals.split(separator: ",").compactMap { Int($0) }) }
    private func intervalLabel(_ value: Int) -> String {
        switch value { case 1440: return "D"; case 10080: return "W"; case 43200: return "M"; default: return value < 60 ? "\(value)m" : "\(value / 60)h" }
    }
    @AppStorage("stockChartSession") private var session = "rth"
    @State private var draftSize = PhoneOrderQuantity()
    private var quantityScope: String { "\(store.address)|\(store.trading.accountEpoch ?? "")|\(chartID ?? 0)|\(selectedOrderGroup)" }
    private var quantity: String {
        get {
            draftSize.text(scope: quantityScope, type: chartType, state: paperState, packet: packet,
                           conID: chartID, epoch: store.trading.accountEpoch, isCurrent: received != nil)
        }
        nonmutating set { draftSize.edit(newValue, for: quantityScope) }
    }
    @State private var entryReference = ChartEntryReference.draft("0")
    private var entry: String {
        get { entryReference.text(brokerActive: paperActive) }
        nonmutating set { entryReference = .draft(newValue) }
    }
    @State private var entryType = "LMT"
    @State private var joinSide = 0
    @State private var joinRevision = 0
    @State private var joinReview: PhoneJoinReview?
    @State private var joinIssuedAt: Date?
    @State private var showInfo = false
    private struct PositionReview: Identifiable {
        enum Kind { case close, breakEven, cancelEntry }
        var createsOptionStop = false
        var optionMid = false
        var cost: Double?
        let kind: Kind
        var snapshot: [[String: Any]] = []
        let id = UUID()
        let base: String, epoch: String, group: String, ref: String, symbol: String
        let cid: Int, position: Double, price: Double
    }
    @State private var positionReview: PositionReview?
    @State private var showClosePreview = false
    @State private var previewSide = 0
    @State private var midDirectionContext = ""
    @State private var previewRevision = 0
    @State private var beRevision = 0
    @State private var beApplied = false
    // Existing distances remain the stock profile; other asset classes are independent.
    @AppStorage("chartTPDistance") private var stockTPDistance = "0.20"
    @AppStorage("chartSLDistance") private var stockSLDistance = "0.10"
    @AppStorage("optionChartTPDistance") private var optionTPDistance = "0.20"
    @AppStorage("optionChartSLDistance") private var optionSLDistance = "0.10"
    @AppStorage("futureChartTPDistance") private var futureTPDistance = "2.00"
    @AppStorage("futureChartSLDistance") private var futureSLDistance = "1.00"
    @AppStorage("chartShowProfit") private var showProfit = true
    @AppStorage("chartOneClickTrading") private var oneClickTrading = false
    @AppStorage("chartNoOverlappingLabels") private var noOverlappingLabels = true
    @AppStorage("chartShowPriceLine") private var showPriceLine = true
    @AppStorage("chartPlusButton") private var showPlusButton = true
    @AppStorage("chartShowHoldings") private var showHoldings = true
    @AppStorage("chartOrderExtensionLines") private var showOrderExtensionLines = true
    @AppStorage("chartBarCount") private var rthBarCount = true
    @AppStorage("chartBarCountETH") private var ethBarCount = false
    private var showBarCount: Bool {
        get { session == "rth" ? rthBarCount : ethBarCount }
        nonmutating set { if session == "rth" { rthBarCount = newValue } else { ethBarCount = newValue } }
    }
    @AppStorage("chartBarCountFrame") private var barCountFrame = 1440
    @AppStorage("chartBarCountSize") private var barCountSize = "tiny"
    @AppStorage("chartBarCountColor") private var barCountColor = "#521c6e"
    @AppStorage("chartBarCountOpacityV1") private var barCountOpacity = 66.0
    @AppStorage("chartBarCountOpacityMigrationV1") private var barCountOpacityMigrated = false
    @AppStorage("chartBarCountLimit") private var barCountLimit = true
    @AppStorage("chartBarCountBars") private var barCountBars = 162
    private var barCountColorBinding: Binding<Color> {
        Binding(get: { CustomPalette.color(barCountColor) ?? .purple }, set: { color in
            var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
            UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a)
            barCountColor = String(format: "#%02X%02X%02X", Int(r*255), Int(g*255), Int(b*255))
        })
    }
    @AppStorage("chartShowPositionProfit") private var showPositionProfit = false
    @AppStorage("chartShowBracketProfit") private var showBracketProfit = true
    @AppStorage("chartShowExecutions") private var showExecutions = true
    @AppStorage("chartShowExecutionLabels") private var showExecutionLabels = true
    @AppStorage("chartPositionProfitUnit") private var positionProfitUnit = "money"
    @AppStorage("chartBracketProfitUnit") private var bracketProfitUnit = "money"
    @AppStorage("chartShowATR") private var showStandardATR = true
    @AppStorage("chartOptionShowATR") private var showOptionATR = false
    private var showATR: Bool {
        get { chartType == "OPT" ? showOptionATR : showStandardATR }
        nonmutating set {
            if chartType == "OPT" { showOptionATR = newValue }
            else { showStandardATR = newValue }
        }
    }
    @AppStorage("chartATRLength") private var atrLength = 4
    @AppStorage("chartIndicatorCollapsedV2") private var indicatorCollapsed = true
    @AppStorage("chartIndicatorVisible") private var indicatorVisible = true
    @AppStorage("chartIndicatorTimeframeVisibilityV1") private var timeframeVisibilityJSON = ""
    private var timeframeVisibility: IndicatorTimeframeVisibility { IndicatorTimeframeVisibility(json: timeframeVisibilityJSON) }
    private var indicatorsActive: Bool { indicatorVisible && timeframeVisibility.allows(interval) }
    private var expandedIndicatorsActive: Bool { indicatorVisible && timeframeVisibility.allowsAdditionalIndicators(interval) }
    private var timeframeVisibilityBinding: Binding<IndicatorTimeframeVisibility> {
        Binding(get: { timeframeVisibility }, set: { timeframeVisibilityJSON = $0.json })
    }
    @AppStorage("chartEMAFrame") private var emaFrame = 0
    @AppStorage("chartExtraEMAsV1") private var extraEMAJSON = ""
    @AppStorage("chartVolatilityV1") private var volatilityJSON = ""
    @AppStorage("chartVolatilityMobileDefaultV2") private var volatilityMobileDefaultApplied = false
    @AppStorage("chartVolatilityGaugeCenterV2") private var volatilityGaugeCenterApplied = false
    @State private var moonshineRules = MoonshineRulesModel()
    private var moonshineAccount: NotificationAccount? { .current(store) }
    @State private var volatilityData: [String: Any] = [:]
    @State private var volatilityContext = ""
    private var volatilitySettings: VolatilitySettings {
        let value = volatilityJSON.data(using: .utf8).flatMap { try? JSONDecoder().decode(VolatilitySettings.self, from: $0) } ?? VolatilitySettings()
        return store.demo ? value : moonshineRules.rules?.applying(to: value) ?? value
    }
    private var volatilityBinding: Binding<VolatilitySettings> {
        Binding(get: { volatilitySettings }, set: { value in
            let expectedAccount = moonshineAccount, expectedVersion = moonshineRules.rules?.version
            if !store.demo { Task { await moonshineRules.save(value, account: expectedAccount, version: expectedVersion) } }
            let local = store.demo ? value : moonshineRules.rules?.applying(to: value) ?? value
            if let data = try? JSONEncoder().encode(local), let text = String(data: data, encoding: .utf8) { volatilityJSON = text }
        })
    }
    private var volatilityFamily: String? { VolatilitySettings.family(symbol: selectedContract["symbol"] as? String ?? position.symbol, type: chartType) }
    private var volatilitySource: String { volatilitySettings.dictionary[volatilityFamily ?? ""] as? String ?? "" }
    private var volatilityRequestKey: String { context + (store.trading.accountEpoch ?? "") + volatilitySource + String(moonshineRules.rules?.version ?? 0) + String(expandedIndicatorsActive && volatilitySettings.channels) }
    private var volatilityDisplay: [String: Any] {
        var value = volatilitySettings.dictionary
        value["rulesVersion"] = moonshineRules.rules?.version ?? 0
        if !expandedIndicatorsActive { value["channels"] = false; value["gauge"] = false }
        return value
    }
    @State private var emaFrames: [String: Any] = [:]
    @State private var emaFrameContext = ""
    @State private var emaHistoryNotice: String?
    private let emaIntervals = [0, 1, 3, 5, 10, 15, 30, 60, 240, 1440, 10080, 43200]
    private var extraEMAs: [ExtraEMA] {
        guard let data = extraEMAJSON.data(using: .utf8), let values = try? JSONDecoder().decode([ExtraEMA].self, from: data), values.count == 2 else { return ExtraEMA.defaults }
        return values
    }
    private func extraBinding<T>(_ index: Int, _ path: WritableKeyPath<ExtraEMA, T>) -> Binding<T> {
        Binding(get: { extraEMAs[index][keyPath: path] }, set: { value in
            var all = extraEMAs; all[index][keyPath: path] = value
            if let data = try? JSONEncoder().encode(all), let text = String(data: data, encoding: .utf8) { extraEMAJSON = text }
        })
    }
    private func extraColor(_ index: Int) -> Binding<Color> {
        Binding(get: { CustomPalette.color(extraEMAs[index].color) ?? .gray }, set: { color in
            var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
            UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a)
            extraBinding(index, \.color).wrappedValue = String(format: "#%02X%02X%02X", Int(r*255), Int(g*255), Int(b*255))
        })
    }
    @ViewBuilder private func frameChoices() -> some View {
        ForEach(emaIntervals, id: \.self) { value in Text(value == 0 ? "Chart" : intervalLabel(value)).tag(value) }
    }
    @ViewBuilder private func extraEMASection(_ index: Int) -> some View {
        Section("EMA \(index + 2)") {
            if indicatorTab == "Inputs" {
                Picker("Timeframe", selection: extraBinding(index, \.timeframe)) { frameChoices() }
                Stepper("Length: \(extraEMAs[index].length)", value: extraBinding(index, \.length), in: 1...500)
                Picker("Source", selection: extraBinding(index, \.source)) {
                    ForEach(["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"], id: \.self) { Text($0.uppercased()).tag($0) }
                }
                Stepper("Offset: \(extraEMAs[index].offset)", value: extraBinding(index, \.offset), in: -100...100)
            } else if indicatorTab == "Style" {
                Toggle("Show EMA \(index + 2)", isOn: extraBinding(index, \.enabled))
                ColorPicker("Line color", selection: extraColor(index), supportsOpacity: false)
                Stepper("Line width: \(extraEMAs[index].width)", value: extraBinding(index, \.width), in: 1...4)
                Picker("Line style", selection: extraBinding(index, \.style)) { Text("Solid").tag(0); Text("Dotted").tag(1); Text("Dashed").tag(2) }
                Toggle("Stepped line", isOn: extraBinding(index, \.stepped))
            }
        }
    }
    private var requestedEMAFrames: [Int] {
        guard expandedIndicatorsActive else { return [] }
        var frames = extraEMAs.filter { $0.enabled }.map { $0.timeframe }
        if showEMA { frames.append(emaFrame) }
        if session == "rth" && pvSettings.enabled && !pvSettings.baseChart { frames += pvSettings.rows.filter { $0.enabled }.map { $0.frame } }
        return Array(Set(frames.filter { $0 > 0 && $0 != interval })).sorted()
    }
    private var emaCacheKey: String { "ema-history-\(cacheKey)-" + requestedEMAFrames.map(String.init).joined(separator: ",") }
    private var emaRequestKey: String { context + requestedEMAFrames.map(String.init).joined(separator: ",") }
    @AppStorage("chartShowEMA") private var showEMA = true
    @AppStorage("chartEMALength") private var emaLength = 20
    @AppStorage("chartEMASource") private var emaSource = "close"
    @AppStorage("chartEMAOffset") private var emaOffset = 0
    @AppStorage("chartEMADynamic") private var emaDynamic = true
    @AppStorage("chartEMAColor") private var emaColor = "#f9f1db"
    @AppStorage("chartEMAWidth") private var emaWidth = 1
    @AppStorage("chartEMAStyle") private var emaStyle = 0
    @State private var showIndicatorSettings = false
    @State private var indicatorTab = "Inputs"
    private var emaColorBinding: Binding<Color> {
        Binding(get: {
            let rgb = Int(emaColor.dropFirst(), radix: 16) ?? 0xf9f1db
            return Color(red: Double((rgb >> 16) & 255) / 255, green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
        }, set: { color in
            var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
            UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a)
            emaColor = String(format: "#%02X%02X%02X", Int(r * 255), Int(g * 255), Int(b * 255))
        })
    }
    @AppStorage("chartIndicatorTemplatesV1") private var indicatorTemplatesJSON = "[]"
    @State private var templateName = ""
    @State private var namingTemplate = false
    @State private var replacingTemplate = false
    private var indicatorTemplates: [IndicatorTemplate] {
        guard let data = indicatorTemplatesJSON.data(using: .utf8),
              let rows = try? JSONDecoder().decode([IndicatorTemplate].self, from: data) else { return [] }
        return rows
    }
    private var indicatorSnapshot: IndicatorSettingsSnapshot {
        IndicatorSettingsSnapshot(timeframeVisibilityJSON: timeframeVisibilityJSON, volatilityJSON: volatilityJSON, fvg: fvgSettings, previousValues: pvSettings, showEMA: showEMA, emaLength: emaLength, emaSource: emaSource, emaOffset: emaOffset, emaFrame: emaFrame, emaDynamic: emaDynamic, emaColor: emaColor, emaWidth: emaWidth, emaStyle: emaStyle, extraEMAJSON: extraEMAJSON, showATR: showATR, atrLength: atrLength, showBarCount: showBarCount, barCountFrame: barCountFrame, barCountSize: barCountSize, barCountColor: barCountColor, barCountOpacity: barCountOpacity, barCountLimit: barCountLimit, barCountBars: barCountBars, indicatorVisible: indicatorVisible)
    }
    private func saveIndicatorTemplates(_ rows: [IndicatorTemplate]) {
        if let data = try? JSONEncoder().encode(rows), let text = String(data: data, encoding: .utf8) {
            indicatorTemplatesJSON = text
        }
    }
    private func applyIndicatorTemplate(_ settings: IndicatorSettingsSnapshot) {
        timeframeVisibilityJSON = settings.timeframeVisibilityJSON ?? ""
        volatilityJSON = settings.volatilityJSON ?? ""
        saveFVG(settings.fvg ?? FVGSettings())
        savePV(settings.previousValues ?? PreviousValuesSettings())
        showEMA = settings.showEMA
        emaLength = settings.emaLength
        emaSource = settings.emaSource
        emaOffset = settings.emaOffset
        emaFrame = settings.emaFrame
        emaDynamic = settings.emaDynamic
        emaColor = settings.emaColor
        emaWidth = settings.emaWidth
        emaStyle = settings.emaStyle
        extraEMAJSON = settings.extraEMAJSON
        showATR = settings.showATR
        atrLength = settings.atrLength
        showBarCount = settings.showBarCount
        barCountFrame = settings.barCountFrame
        barCountSize = settings.barCountSize
        barCountColor = settings.barCountColor
        barCountOpacity = settings.barCountOpacity
        barCountLimit = settings.barCountLimit
        barCountBars = settings.barCountBars
        indicatorVisible = settings.indicatorVisible
    }
    private var cleanTemplateName: String { templateName.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canSaveIndicatorTemplate: Bool {
        !cleanTemplateName.isEmpty && cleanTemplateName.count <= 40
    }
    private func storeNamedIndicatorTemplate() {
        guard canSaveIndicatorTemplate else { return }
        var rows = indicatorTemplates
        if let index = rows.firstIndex(where: { $0.name.caseInsensitiveCompare(cleanTemplateName) == .orderedSame }) {
            rows[index].settings = indicatorSnapshot
        } else {
            rows.append(IndicatorTemplate(name: cleanTemplateName, settings: indicatorSnapshot))
        }
        saveIndicatorTemplates(rows)
        namingTemplate = false
    }
    private var saveIndicatorTemplateSheet: some View {
        NavigationStack {
            Form {
                Section("Template name") {
                    HStack {
                        TextField("New template name", text: $templateName)
                            .autocorrectionDisabled().submitLabel(.done)
                        if !indicatorTemplates.isEmpty {
                            Menu {
                                ForEach(indicatorTemplates) { item in
                                    Button(item.name) { templateName = item.name }
                                }
                            } label: { Image(systemName: "chevron.down") }
                            .accessibilityLabel("Choose existing template")
                        }
                    }
                }
            }
            .navigationTitle("Save indicator template")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { namingTemplate = false } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        if indicatorTemplates.contains(where: { $0.name.caseInsensitiveCompare(cleanTemplateName) == .orderedSame }) {
                            replacingTemplate = true
                        } else { storeNamedIndicatorTemplate() }
                    }.disabled(!canSaveIndicatorTemplate)
                }
            }
            .alert("Replace template?", isPresented: $replacingTemplate) {
                Button("Cancel", role: .cancel) {}
                Button("Replace") { storeNamedIndicatorTemplate() }
            } message: { Text("Replace the saved settings for \(cleanTemplateName)?") }
        }.presentationDetents([.medium, .large])
    }
    private func applyDefaultIndicatorTemplate() {
        timeframeVisibilityJSON = ""
        saveFVG(FVGSettings())
        savePV(PreviousValuesSettings())
                        emaFrame = 0; extraEMAJSON = ""
                        showBarCount = session == "rth"; barCountFrame = 1440; barCountSize = "tiny"; barCountColor = "#521c6e"; barCountOpacity = 66; barCountLimit = true; barCountBars = 162
                        indicatorVisible = true; showEMA = true; emaLength = 20; emaSource = "close"; emaOffset = 0
                        emaDynamic = true; emaColor = "#f9f1db"; emaWidth = 1; emaStyle = 0
                        showATR = chartType != "OPT"; atrLength = 4

    }
    private var indicatorTemplateSection: some View {
        Section("Indicator templates") {
            Button("Save Indicator Template As…") { templateName = ""; namingTemplate = true }
            Button("Apply Default Indicator Template") { applyDefaultIndicatorTemplate() }
            ForEach(indicatorTemplates) { item in
                HStack {
                    Button { applyIndicatorTemplate(item.settings) } label: {
                        HStack {
                            Text(verbatim: item.name)
                            Spacer()
                            if item.settings == indicatorSnapshot { Image(systemName: "checkmark") }
                        }.contentShape(Rectangle())
                    }.buttonStyle(.plain)
                    Menu {
                        Button("Update with current settings") {
                            templateName = item.name
                            namingTemplate = true
                        }
                        Button("Delete", role: .destructive) {
                            saveIndicatorTemplates(indicatorTemplates.filter { $0.id != item.id })
                        }
                    } label: { Image(systemName: "ellipsis.circle").padding(.leading, 8) }
                    .accessibilityLabel(Text("Template actions: \(item.name)"))
                }
            }
        }
    }
    @AppStorage("chartFVGSettingsV1") private var fvgJSON = ""
    private var fvgSettings: FVGSettings {
        (try? JSONDecoder().decode(FVGSettings.self, from: Data(fvgJSON.utf8))) ?? FVGSettings()
    }
    private func saveFVG(_ value: FVGSettings) {
        var checked = value
        checked.atrFactor = value.atrFactor.isFinite ? max(0, value.atrFactor) : 0.05
        if let data = try? JSONEncoder().encode(checked) { fvgJSON = String(decoding: data, as: UTF8.self) }
    }
    private func fvgBinding<T>(_ path: WritableKeyPath<FVGSettings, T>) -> Binding<T> {
        Binding(get: { fvgSettings[keyPath: path] }, set: { value in
            var settings = fvgSettings; settings[keyPath: path] = value; saveFVG(settings)
        })
    }
    private func fvgColor(_ path: WritableKeyPath<FVGSettings, String>) -> Binding<Color> {
        Binding(get: { CustomPalette.color(fvgSettings[keyPath: path]) ?? .orange }, set: { color in
            var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
            UIColor(color).getRed(&r, green: &g, blue: &b, alpha: &a)
            fvgBinding(path).wrappedValue = String(format: "#%02X%02X%02X", Int(r*255), Int(g*255), Int(b*255))
        })
    }
    private var fvgDisplay: [String: Any] {
        var result = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(fvgSettings))) as? [String: Any] ?? [:]
        result["enabled"] = fvgSettings.enabled && expandedIndicatorsActive
        return result
    }
    @ViewBuilder private var fvgSection: some View {
        Section("FVG") {
            if indicatorTab == "Inputs" {
                Toggle("Confirmed Close Only", isOn: fvgBinding(\.confirmed))
                Toggle("Show Open Portion Only", isOn: fvgBinding(\.shrink))
                Stepper("Max FVGs: \(fvgSettings.maxCount)", value: fvgBinding(\.maxCount), in: 1...50)
                Stepper("Min Gap Ticks: \(fvgSettings.minTicks)", value: fvgBinding(\.minTicks), in: 0...100)
                HStack { Text("Min Gap ATR Factor"); TextField("0.05", value: fvgBinding(\.atrFactor), format: .number).keyboardType(.decimalPad).multilineTextAlignment(.trailing) }
            } else if indicatorTab == "Style" {
                Toggle("Show Unfilled FVG", isOn: fvgBinding(\.enabled))
                ColorPicker("Bullish FVG", selection: fvgColor(\.bullColor), supportsOpacity: false)
                Slider(value: fvgBinding(\.bullOpacity), in: 0...100, step: 1) { Text("Bullish opacity") }
                ColorPicker("Bearish FVG", selection: fvgColor(\.bearColor), supportsOpacity: false)
                Slider(value: fvgBinding(\.bearOpacity), in: 0...100, step: 1) { Text("Bearish opacity") }
            }
        }
    }
    @AppStorage("chartPreviousValuesV1") private var pvJSON = ""
    private var pvSettings: PreviousValuesSettings {
        guard let value = try? JSONDecoder().decode(PreviousValuesSettings.self, from: Data(pvJSON.utf8)), value.rows.count == 3 else { return PreviousValuesSettings() }
        return value
    }
    private func savePV(_ settings: PreviousValuesSettings) {
        if let data = try? JSONEncoder().encode(settings) { pvJSON = String(decoding: data, as: UTF8.self) }
    }
    private func pvBinding<T>(_ path: WritableKeyPath<PreviousValuesSettings,T>) -> Binding<T> {
        Binding(get: { pvSettings[keyPath: path] }, set: { v in var s = pvSettings; s[keyPath: path] = v; savePV(s) })
    }
    private func pvRowBinding<T>(_ i: Int, _ path: WritableKeyPath<PreviousValueRow,T>) -> Binding<T> {
        Binding(get: { pvSettings.rows[i][keyPath: path] }, set: { v in var s = pvSettings; s.rows[i][keyPath: path] = v; savePV(s) })
    }
    private func pvColor(_ i: Int) -> Binding<Color> {
        Binding(get: { CustomPalette.color(pvSettings.rows[i].color) ?? .gray }, set: { c in
            var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
            UIColor(c).getRed(&r, green: &g, blue: &b, alpha: &a)
            pvRowBinding(i, \.color).wrappedValue = String(format: "#%02X%02X%02X", Int(r*255), Int(g*255), Int(b*255))
        })
    }
    private var pvDisplay: [String: Any] {
        var value = (try? JSONSerialization.jsonObject(with: JSONEncoder().encode(pvSettings))) as? [String: Any] ?? [:]
        value["enabled"] = session == "rth" && pvSettings.enabled && expandedIndicatorsActive
        return value
    }
    private var pvSection: some View {
        Section("Previous Values") {
            if indicatorTab == "Inputs" {
                Picker("Display", selection: pvBinding(\.display)) { ForEach(["Today","TimeFrame","All"], id: \.self) { Text(LocalizedStringKey($0)).tag($0) } }
                Toggle("Base On Chart", isOn: pvBinding(\.baseChart))
            } else if indicatorTab == "Style" {
                Toggle("Previous Values", isOn: pvBinding(\.enabled))
                Toggle("Draw By Line", isOn: pvBinding(\.lineDraw))
            }
            ForEach(0..<3, id: \.self) { i in
                if indicatorTab == "Inputs" {
                    Picker("Timeframe \(i+1)", selection: pvRowBinding(i, \.frame)) {
                        ForEach(emaIntervals.filter { $0 > 0 }, id: \.self) { Text(intervalLabel($0)).tag($0) }
                    }
                    Picker("Source \(i+1)", selection: pvRowBinding(i, \.source)) {
                        ForEach(["close","high","low","open","hl/2","hlc3","ohlc/4","hlcc/4","CurrentOpen"], id: \.self) { Text(LocalizedStringKey(["close":"Close price", "open":"Open price", "high":"High price", "low":"Low price"][$0] ?? $0)).tag($0) }
                    }
                } else if indicatorTab == "Style" {
                    Toggle("Level \(i+1)", isOn: pvRowBinding(i, \.enabled))
                    ColorPicker("Color \(i+1)", selection: pvColor(i), supportsOpacity: false)
                    Picker("Line style \(i+1)", selection: pvRowBinding(i, \.style)) {
                        ForEach(["solid","dotted","dashed","arrow_left","arrow_right","arrow_both"], id: \.self) { Text(LocalizedStringKey($0)).tag($0) }
                    }
                    Stepper("Width \(i+1): \(pvSettings.rows[i].width)", value: pvRowBinding(i, \.width), in: 1...4)
                }
            }
        }
    }
    private var indicatorSettings: some View {
        NavigationStack {
            Form {
                Picker("Settings", selection: $indicatorTab) {
                    Text("Inputs").tag("Inputs"); Text("Style").tag("Style"); Text("Visibility").tag("Visibility")
                }.pickerStyle(.segmented)
                if indicatorTab == "Visibility" {
                    IndicatorTimeframeVisibilitySection(settings: timeframeVisibilityBinding)
                } else {
                if indicatorTab == "Style" {
                    Section("Indicators") { Toggle("Show indicators", isOn: $indicatorVisible) }
                }
                VolatilitySettingsSections(settings: volatilityBinding, tab: indicatorTab, sharedRulesEditable: store.demo || (moonshineRules.rules != nil && !moonshineRules.busy))
                if indicatorTab == "Inputs" && !store.demo {
                    Section("Shared MoonShine rules") {
                        NoticeText(moonshineRules.message).font(.footnote)
                        Button("Refresh rules") { Task { await moonshineRules.refresh() } }.disabled(moonshineRules.busy)
                    }
                }
                if indicatorTab == "Inputs" {
                    Section("EMA") {
                        Stepper("Length: \(emaLength)", value: $emaLength, in: 1...500)
                        Picker("Source", selection: $emaSource) {
                            ForEach(["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"], id: \.self) { Text($0.uppercased()).tag($0) }
                        }
                        Stepper("Offset: \(emaOffset)", value: $emaOffset, in: -100...100)
                        Picker("Timeframe", selection: $emaFrame) { frameChoices() }
                    }
                } else if indicatorTab == "Style" {
                    Section("EMA") {
                        Toggle("Show EMA", isOn: $showEMA)
                        Toggle("Dynamic colors", isOn: $emaDynamic)
                        ColorPicker("Line color", selection: emaColorBinding, supportsOpacity: false).disabled(emaDynamic)
                        Stepper("Line width: \(emaWidth)", value: $emaWidth, in: 1...4)
                        Picker("Line style", selection: $emaStyle) {
                            Text("Solid").tag(0); Text("Dotted").tag(1); Text("Dashed").tag(2)
                        }
                    }
                }
                Section("Bar Count") {
                    if indicatorTab == "Inputs" {
                        Picker("Reset timeframe", selection: $barCountFrame) {
                            Text("1 hour").tag(60); Text("1 day").tag(1440); Text("1 week").tag(10080); Text("1 month").tag(43200)
                        }
                        Toggle("Limit rendering range", isOn: $barCountLimit)
                        ChartBarCountInput(value: $barCountBars).disabled(!barCountLimit)
                        Text("Every third bar, plus the reference indicator’s highlighted counts.").font(.caption).foregroundStyle(.secondary)
                    } else if indicatorTab == "Style" {
                        Toggle("Bar Count", isOn: Binding(get: { showBarCount }, set: { showBarCount = $0 }))
                        Picker("Label size", selection: $barCountSize) {
                            ForEach(["auto", "tiny", "small", "normal", "large", "huge"], id: \.self) { Text(LocalizedStringKey($0.capitalized)).tag($0) }
                        }
                        ColorPicker("Label color", selection: barCountColorBinding, supportsOpacity: false)
                        HStack { Text("Opacity"); Spacer(); Text((barCountOpacity / 100).formatted(.percent.precision(.fractionLength(0)))).monospacedDigit() }
                        Slider(value: $barCountOpacity, in: 0...100, step: 1)
                    }
                }
                extraEMASection(0)
                extraEMASection(1)
                pvSection
                fvgSection
                indicatorTemplateSection
                Section {
                    Text("Changes apply immediately and are saved.").font(.caption).foregroundStyle(.secondary)

                }
                // Keep ATR last; add future indicator sections above this trailing section.
                if indicatorTab == "Inputs" {
                    Section("ATR") { Stepper("Length: \(atrLength)", value: $atrLength, in: 1...200) }
                } else {
                    Section("ATR") { Toggle("Show ATR", isOn: Binding(get: { showATR }, set: { showATR = $0 })) }
                }
                }
            }.navigationTitle("Indicators").navigationBarTitleDisplayMode(.inline)
                .toolbar { Button("Done") { showIndicatorSettings = false } }
                .sheet(isPresented: $namingTemplate) { saveIndicatorTemplateSheet }

        }
    }
    private func makePreview(side: Int) {
        guard !tradingLocked, !paperBusy else { return }
        if paperState["can_preview_new_entry"] as? Bool == true {
            newIndependentOrder(previewDirection: side)
            return
        }
        guard !paperActive else { return }
        let price = validEntry > 0 ? validEntry : ((packet["bars"] as? [[String: Any]])?.last?["close"] as? Double ?? 0)
        guard price > 0 else { return }
        entry = String(price); previewSide = side; midDirectionContext = joinMidContext; previewRevision += 1
    }
    @State private var adjustmentAction = ""
    @State private var adjustmentQuantity = 1
    @State private var showAdjustment = false
    @State private var adjustmentRef = ""
    @State private var adjustmentCID: Int?
    private var canAdd: Bool { paperState["add_allowed"] as? Bool ?? (paperState["scalable"] as? Bool == true) }
    private var canTrim: Bool { paperState["trim_allowed"] as? Bool ?? (paperState["scalable"] as? Bool == true) }
    private var adjustmentAllowed: Bool {
        paperEnabled && !paperBusy && paperState["known"] as? Bool == true && positionSize > 0 && (adjustmentAction == "trim" ? canTrim : canAdd)
    }
    private var createsOptionStop: Bool {
        chartType == "OPT" && positionSize > 0 && (paperState["sl"] as? Double ?? 0) == 0
    }
    private var breakEvenUnavailable: Bool {
        if paperBusy || (store.chartTradingAvailable && !paperEnabled) ||
            (packet["price_rules"] as? [[String: Any]])?.isEmpty != false { return true }
        if paperEnabled {
            guard paperState["be_allowed"] as? Bool == true else { return true }
            if createsOptionStop {
                return (paperState["entry"] as? Double ?? 0) <= 0 || TradeRules.hasOptionExit(paperState)
            }
        } else if protectionOption(chartType, "sl") == "off" || beApplied { return true }
        return validEntry <= 0
    }
    private var positionSize: Int { Int(abs(paperState["position"] as? Double ?? 0)) }
    private var adjustmentLimit: Int { adjustmentAction == "trim" ? min(positionSize, (paperState["trim_available"] as? NSNumber)?.intValue ?? positionSize) : ((paperState["add_available"] as? NSNumber)?.intValue ?? 0) }
    @State private var showChartStatus = false
    private var chartNotices: [String] {
        var messages: [String] = []
        if chartValidationCID == chartID, !chartValidationMessage.isEmpty { messages.append(chartValidationMessage) }
        if let message = paperMessage, !message.isEmpty { messages.append(message) }
        if positionSize > 0 {
            if let reason = paperState["protection_block_reason"] as? String, !reason.isEmpty { messages.append(reason) }
            if paperState["manual_stop_quantity"] as? Bool == true && (paperState["sl"] as? Double ?? 0) > 0 {
                messages.append("Adjust SL quantity manually after Trim fills.")
            }
            if paperState["add_block_reason"] as? String == "option_opposite_orders" {
                messages.append("Cancel TP/SL/Trim and wait for confirmed cancellation before Add; IB forbids opposite orders on this option.")
            }
        }
        return messages
    }
    @State private var showDisplaySettings = false
    private var chartDisplay: [String: Any] {
        ["terminalSingleChart": true, "tradingLocked": tradingLocked, "noOverlappingLabels": noOverlappingLabels, "plusButton": showPlusButton, "showPriceLine": showPriceLine, "rightClickTrading": oneClickTrading, "volatility": volatilityDisplay, "volatilityData": volatilityContext == volatilityRequestKey ? volatilityData : [:], "nativeCompact": true, "previousValues": pvDisplay, "fvg": fvgDisplay, "holdingsVisible": showHoldings, "orderExtensionLines": showOrderExtensionLines, "barCount": showBarCount && expandedIndicatorsActive, "barCountFrame": barCountFrame, "barCountSize": barCountSize, "barCountColor": barCountColor, "barCountOpacity": barCountOpacity, "barCountLimit": barCountLimit, "barCountBars": barCountBars, "emaFrame": interval >= 60 ? 0 : emaFrame, "extraEMAs": extraEMAs.map { ["enabled": $0.enabled && expandedIndicatorsActive, "timeframe": $0.timeframe, "length": $0.length, "source": $0.source, "offset": $0.offset, "color": $0.color + "ab", "width": $0.width, "style": $0.style, "stepped": $0.stepped] as [String: Any] }, "emaFrames": emaFrameContext == emaRequestKey ? emaFrames : [:], "indicatorCollapsed": indicatorCollapsed, "indicatorVisible": indicatorVisible, "ema": showEMA && indicatorsActive, "emaLength": interval >= 60 ? 20 : emaLength, "emaSource": interval >= 60 ? "close" : emaSource, "emaOffset": interval >= 60 ? 0 : emaOffset,
         "emaDynamic": emaDynamic, "emaColor": emaColor + "ab", "emaWidth": emaWidth, "emaStyle": emaStyle,
         "atr": showATR && indicatorsActive, "atrLength": atrLength, "profit": showHoldings && showProfit, "positions": showHoldings && showPositionProfit, "brackets": showHoldings && showBracketProfit,
         "executions": showExecutions, "executionLabels": showExecutionLabels,
         "positionUnit": positionProfitUnit, "bracketUnit": bracketProfitUnit]
    }
    private var chartStatusText: String {
        let chartName = chartType == "OPT" ? "Option chart" : chartType == "FUT" ? "Futures chart" : chartType == "IND" ? "Index chart" : "Stock chart"
        if !viewingInactiveDayOrder, !paperStatusText.isEmpty {
            return localizedNotice(paperStatusText, locale: locale)
        }
        let state = !viewingInactiveDayOrder && paperEnabled ? "Trading" : "View"
        return [store.accountModeLabel, chartName, state].map { localizedLabel($0, locale: locale) }.joined(separator: " · ")
    }
    private var viewingInactiveDayOrder: Bool {
        Date().timeIntervalSince(paperReceived ?? .distantPast) < 3 &&
        ChartHistoryPresentation.viewingInactiveDayOrder(paperState, tradingLocked: tradingLocked,
            busy: paperBusy, pending: store.trading.paperPending(base: store.address, conID: chartID ?? 0, groupID: selectedOrderGroup))
    }
    private var paperStatusText: String {
        let rows = paperState["orders"] as? [[String: Any]] ?? []
        if paperBusy { return pendingActionLabel }
        if store.trading.paperPending(base: store.address, conID: chartID ?? 0, groupID: selectedOrderGroup) { return "Confirming this order with IB…" }
        if paperState["sync_error"] as? Bool == true { return "Order updates paused · verify Gateway" }
        if paperState["known"] as? Bool == false { return "Order status unknown · verify Gateway" }
        if store.chartTradingAvailable && paperReceived == nil { return localizedLabel("Loading account…", locale: locale) }
        if hasOrderPreview { return "\(store.accountModeLabel) · Preview · \(previewTIF == "OVERNIGHT" ? "OVT" : previewTIF)" }
        if paperState["rejected"] as? Bool == true { return "Order rejected · verify Gateway" }
        if let progress = paperState["adjustment"] as? [String: Any] {
            return "\(localizedLabel(tradingAccountLabel, locale: locale)) · \(localizedLabel(progress["action"] as? String ?? "close", locale: locale)) · \(localizedLabel(progress["status"] as? String ?? "unknown", locale: locale))"
        }
        if paperState["closing"] as? Bool == true { return "\(tradingAccountLabel) · Closing position · \(paperState["close_status"] as? String ?? "Pending")" }
        if let size = paperState["position"] as? Double, size != 0 { return "\(tradingAccountLabel) · \(size > 0 ? "Long" : "Short") \(abs(size).formatted()) filled" }
        if paperState["status"] as? String == "done" {
            let exit = rows.first { ["tp", "sl", "close"].contains($0["role"] as? String ?? "") && ($0["filled"] as? Double ?? 0) > 0 }
            return exit.map { "\(tradingAccountLabel) · \(($0["role"] as? String ?? "").uppercased()) filled · Flat" } ?? "\(tradingAccountLabel) · Orders finished · Flat"
        }
        if let row = rows.first(where: { $0["role"] as? String == "entry" }) { return "\(tradingAccountLabel) · \(row["status"] as? String ?? "Unknown") · Filled \((row["filled"] as? Double ?? 0).formatted())" }
        return ""
    }
    @State private var templateType = "STK"
    @State private var showTemplate = false
    @State private var templateRevision = 1
    private func distanceBinding(_ type: String, tp: Bool) -> Binding<String> {
        switch type {
        case "FUT": return tp ? $futureTPDistance : $futureSLDistance
        case "OPT": return tp ? $optionTPDistance : $optionSLDistance
        default: return tp ? $stockTPDistance : $stockSLDistance
        }
    }
    private var tpDistance: String { distanceBinding(chartType, tp: true).wrappedValue }
    private var slDistance: String { distanceBinding(chartType, tp: false).wrappedValue }
    private var validTemplate: Bool {
        if !bracketEnabled(templateType) { return true }
        if protectionOption(templateType, "tp") == "off" && protectionOption(templateType, "sl") == "off" { return false }
        return [true, false].allSatisfy { tp in
            (protectionOption(templateType, tp ? "tp" : "sl") == "off") || Double(distanceBinding(templateType, tp: tp).wrappedValue).map { $0.isFinite && $0 > 0 } ?? false
        }
    }
    @State private var packet: [String: Any] = [:]
    @State private var dailyChangeReference: ChartDailyChange.Reference?
    @State private var earlierBars: [[String: Any]] = []
    @State private var earlierBarsKey = ""
    @State private var historyBefore: Double = 0
    @State private var historyRequestRevision = 0
    @State private var historyPageRevision = 0
    @State private var historyEmptyContext = ""
    @State private var historyEmptyBefore: Double = 0
    @State private var historyRequestContext = ""
    private var historyContext: String { context + (store.trading.accountEpoch ?? "") }
    private var pagedHistorySupported: Bool { intervals.contains(interval) }
    @State private var historyNotice = ""
    private func retainingHistory(_ incoming: [String: Any]) -> [String: Any] {
        guard pagedHistorySupported else { return incoming }
        var result = incoming
        if historyEmptyContext == historyContext {
            result["history_empty_before"] = historyEmptyBefore
            result["history_revision"] = historyPageRevision
        }
        guard earlierBarsKey == historyContext else { return result }
        // Incoming stream packets already contain their full recent history. Keep
        // only the missing older prefix; leave delta/sequence delivery unchanged.
        result["bars"] = ChartHistoryBuffer.prepending(earlierBars, to: incoming["bars"] as? [[String: Any]] ?? [])
        result["history_revision"] = historyPageRevision
        return result
    }
    private func requestHistory(_ body: [String: Any]) {
        guard visible, phase == .active, pagedHistorySupported,
              body["con_id"] as? Int == chartID, body["interval"] as? Int == interval,
              body["session"] as? String == session,
              body["account_epoch"] as? String == store.trading.accountEpoch,
              let before = body["before"] as? Double, before.isFinite, before >= 0 else { return }
        guard historyBefore != before || historyRequestContext != historyContext else { return }
        historyBefore = before
        historyRequestContext = historyContext
        historyRequestRevision += 1
    }
    private func loadHistoryPage() async {
        let expected = historyContext, before = historyBefore, minutes = interval, hours = session
        guard visible, phase == .active, !store.demo, historyRequestContext == expected, let cid = chartID,
              pagedHistorySupported, before > 0,
              let epoch = store.trading.accountEpoch, !epoch.isEmpty else { historyNotice = ""; return }
        // Give the first frame and automatic D/W/M expansion a head start.
        do { try await Task.sleep(for: .seconds(2)) } catch { return }
        var emptyResponses = 0
        while !Task.isCancelled && historyContext == expected && historyBefore == before {
            if (packet["bars"] as? [[String: Any]] ?? []).count >= 20000 {
                historyNotice = "History limit reached · use a longer interval"; return
            }
            var delay: Double = 30
            if paperBusy || store.trading.busy { delay = 2 }
            else {
                historyNotice = "Loading earlier history…"
                do {
                    let result = try await store.trading.get("api/portfolio/stock-chart-history/\(cid)", base: store.address,
                        query: [URLQueryItem(name: "interval", value: String(minutes)), URLQueryItem(name: "session", value: hours), URLQueryItem(name: "before", value: String(before))])
                    try Task.checkCancellation()
                    guard historyContext == expected, historyBefore == before,
                          result["con_id"] as? Int == cid, result["interval"] as? Int == minutes,
                          result["session"] as? String == hours else { return }
                    let rows = (result["bars"] as? [[String: Any]] ?? []).filter {
                        guard let time = $0["time"] as? Double else { return false }
                        return time.isFinite && time > 0 && time < before
                    }
                    if !rows.isEmpty {
                        if earlierBarsKey != expected { earlierBars = []; earlierBarsKey = expected }
                        var merged: [Double: [String: Any]] = [:]
                        for row in earlierBars + rows + (packet["bars"] as? [[String: Any]] ?? []) {
                            if let time = row["time"] as? Double, time.isFinite { merged[time] = row }
                        }
                        earlierBars = merged.keys.sorted().suffix(20000).compactMap { merged[$0] }
                        packet["bars"] = earlierBars
                        // A historical insertion must reach WKWebView even when no
                        // new tick sequence has arrived. Subsequent ticks stay deltas.
                        packet["mode"] = "snapshot"
                        historyPageRevision += 1
                        packet["history_revision"] = historyPageRevision
                        packet.removeValue(forKey: "changed_bars")
                        RecentStockCharts.save(packet, key: cacheKey)
                        historyNotice = "Earlier history loaded"
                        return
                    }
                    emptyResponses += 1
                    if emptyResponses >= 2 {
                        historyEmptyContext = expected; historyEmptyBefore = before
                        packet["history_empty_before"] = before
                        historyPageRevision += 1; packet["history_revision"] = historyPageRevision
                        historyNotice = "No earlier bars returned"
                        return
                    }
                    historyNotice = "No earlier bars returned · retrying later"
                } catch {
                    if Task.isCancelled || historyContext != expected { return }
                    delay = (error as? BackendHTTPError)?.status == 503 ? 2 : 30
                    historyNotice = "Earlier history unavailable · retrying"
                }
            }
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
        }
    }
    @State private var notice = "Loading chart…"
    @State private var visible = false
    @State private var received: Date?
    @State private var loadedChartKey = ""
    private var cacheKey: String { "\(store.address)-\(store.trading.accountEpoch ?? "")-\(chartID ?? 0)-\(interval)-\(session)" }
    private var context: String { "\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(chartID ?? 0)-\(interval)-\(session)-\(phase == .active)-\(visible)" }
    private var validEntry: Double { Double(entry).flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? 0 }
    private var chartEntry: Double {
        if paperActive, let position = paperState["position"] as? Double, position != 0 {
            // Do not reuse an earlier ticket's entry if the active position
            // has no price. Its exact portfolio row can still show a cost line.
            guard let price = paperState["entry"] as? Double, price.isFinite, price > 0 else { return 0 }
            return price
        }
        return validEntry
    }
    private var validQuantity: Double { Double(quantity).flatMap { $0.isFinite && $0 > 0 && (paperActive || $0 <= Double(quantityLimit)) && $0.rounded(.towardZero) == $0 ? $0 : nil } ?? 0 }
    private var joinMidContext: String { "\(context)-\(store.trading.accountEpoch ?? "")-\(selectedOrderGroup)" }
    private var midDirectionSelected: Bool { [-1, 1].contains(previewSide) && midDirectionContext == joinMidContext }
    private var joinMidPrice: Double? {
        guard visible, phase == .active, midDirectionSelected else { return nil }
        return TradeRules.optionJoinMid(packet: packet, conID: chartID ?? 0, epoch: store.trading.accountEpoch, received: received)
    }
    private func currentJoinReview(side: Int, price: Double) -> PhoneJoinReview {
        PhoneJoinReview(context: context, group: selectedOrderGroup, generation: packet["generation"] as? String,
                        stream: packet["stream_id"] as? String, side: side, price: price, quantity: validQuantity,
                        tif: previewTIF, protection: protectionOptions, tp: tpDistance, sl: slDistance, initialScope: liveInitialScope)
    }
    private func prepareJoin(side: Int, price: Double) {
        guard !tradingLocked, paperEnabled, !paperBusy, !paperActive, validQuantity > 0 else { return }
        entryType = "LMT"; entry = String(price)
        joinIssuedAt = .now
        joinReview = currentJoinReview(side: side, price: price)
        joinSide = side; joinRevision += 1
    }
    private func joinMid() {
        guard let price = joinMidPrice else { return }
        prepareJoin(side: previewSide, price: price)
    }
    private func joinPrice(_ side: String) -> Double? {
        guard visible, phase == .active else { return nil }
        return TradeRules.joinQuote(side, packet: packet, conID: chartID ?? 0, epoch: store.trading.accountEpoch, received: received)
    }
    private func join(_ side: String) {
        guard let price = joinPrice(side) else { return }
        prepareJoin(side: side == "bid" ? 1 : -1, price: price)
    }
    private func loadEarlierHistory() async {
        guard visible, phase == .active, !store.demo, let cid = chartID, let expectedEpoch = store.trading.accountEpoch, !expectedEpoch.isEmpty,
              interval >= 1440 || (interval == 480 && session == "rth") else { return }
        let expectedContext = context, expectedKey = cacheKey
        let scope = PhoneChartScope(conID: cid, interval: interval, session: session, epoch: expectedEpoch)
        var readyAt: Date?
        while !Task.isCancelled {
            guard context == expectedContext, store.trading.accountEpoch == expectedEpoch else { return }
            let ready = received != nil && packet["con_id"] as? Int == cid && packet["interval"] as? Int == interval && packet["session"] as? String == session && packet["account_epoch"] as? String == expectedEpoch && !(packet["bars"] as? [[String: Any]] ?? []).isEmpty
            if ready, packet["history_expanded"] as? Bool == true, packet["history_refresh_due"] as? Bool != true {
                if interval != 480 { return }
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
                continue
            }
            if !ready { readyAt = nil }
            if ready && readyAt == nil { readyAt = .now }
            if let readyAt, Date().timeIntervalSince(readyAt) >= 2, !paperBusy, !store.trading.busy {
                do {
                    let result = try await store.trading.get("api/portfolio/stock-chart/\(cid)", base: store.address,
                        query: [URLQueryItem(name: "interval", value: String(interval)), URLQueryItem(name: "session", value: session), URLQueryItem(name: "defer_history", value: "1"), URLQueryItem(name: "expand_history", value: "1")])
                    try Task.checkCancellation()
                    guard context == expectedContext, store.trading.accountEpoch == expectedEpoch, result["con_id"] as? Int == cid, result["account_epoch"] as? String == expectedEpoch else { return }
                    if scope.accepts(result, after: packet) {
                        packet = retainingHistory(result); received = .now; packet["chart_received_at"] = Date().timeIntervalSince1970
                        RecentStockCharts.save(packet, key: expectedKey)
                    }
                    if result["history_expanded"] as? Bool == true && interval != 480 { return }
                } catch { if Task.isCancelled { return } }
                // Optional history may wait; current candles and order state keep refreshing.
                let delay = interval == 480 ? max(2, packet["history_retry_after"] as? Double ?? 30) : 30
                do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            } else {
                do { try await Task.sleep(for: .milliseconds(250)) } catch { return }
            }
        }
    }
    private var distancePresets: [String] {
        switch templateType {
        case "OPT": return ["0.05", "0.1", "0.2", "0.3", "0.5", "1", "2", "3", "5", "10"]
        case "FUT": return ["5", "10", "20", "30", "50", "75", "100", "150", "200", "300", "500"]
        default: return ["1", "2", "3", "5", "10", "15", "20", "30", "50", "75", "100"]
        }
    }
    private func distanceRow(_ title: String, value: Binding<String>) -> some View {
        HStack {
            Text(title)
            Spacer()
            TextField(title, text: value).keyboardType(.decimalPad)
                .multilineTextAlignment(.trailing).frame(width: 80)
            Menu {
                ForEach(distancePresets, id: \.self) { distance in
                    Button {
                        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
                        value.wrappedValue = distance
                    } label: {
                        if Double(value.wrappedValue) == Double(distance) {
                            Label(distance, systemImage: "checkmark")
                        } else { Text(distance) }
                    }
                }
            } label: { Image(systemName: "chevron.up.chevron.down").frame(width: 36, height: 44) }
                .accessibilityLabel(title + " price distance")
        }
    }
    var body: some View {
        VStack(spacing: 8) {
            HStack(spacing: 4) {
                Button { showSymbols = true } label: { Image(systemName: "magnifyingglass").frame(width: 30, height: 40) }.buttonStyle(.plain).accessibilityLabel("Search chart symbol")
                GeometryReader { geometry in
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 2) {
                        ForEach(intervals.filter { favorites.contains($0) }, id: \.self) { value in
                            Button { interval = value } label: {
                                Text(intervalLabel(value))
                                    .font(.system(size: 13, weight: interval == value ? .semibold : .regular))
                                    .fixedSize().padding(.horizontal, 9)
                                    .frame(minWidth: max(0, (geometry.size.width - 8) / CGFloat(max(1, min(5, favorites.count)))), minHeight: 40)
                                    .background(interval == value ? Color.secondary.opacity(0.25) : .clear, in: RoundedRectangle(cornerRadius: 6))
                            }.buttonStyle(.plain)
                                .accessibilityAddTraits(interval == value ? .isSelected : [])
                        }
                    }
                }
                }.frame(height: 44)
                Button { showIntervals = true } label: {
                    Image(systemName: "chevron.down").font(.caption).frame(width: 24, height: 44)
                }.buttonStyle(.plain).accessibilityLabel("Timeframe").accessibilityValue(intervalLabel(interval))
                Picker("Session", selection: $session) {
                    Text("RTH").tag("rth"); Text("ETH").tag("all")
                }.fixedSize()
                Button { fullScreen.toggle() } label: {
                    Image(systemName: fullScreen ? "arrow.down.right.and.arrow.up.left" : "viewfinder")
                        .frame(width: 36, height: 44)
                }.buttonStyle(.plain).accessibilityLabel(fullScreen ? "Exit full screen" : "Full screen")
            }
            StockChartWeb(backendAddress: store.address, executions: executionCID == chartID ? accountExecutions : [], holdings: ChartHoldingOverlay.rows(positions: store.portfolio?.positions ?? [], conID: chartID, symbol: selectedContract["symbol"] as? String ?? position.symbol, type: chartType, chinese: locale.language.languageCode?.identifier == "zh"), display: chartDisplay, drawingKey: "\(store.address)-\(chartID ?? 0)", packet: packet, entry: chartEntry, quantity: validQuantity, dark: colors == .dark, entryType: entryType, joinSide: joinReview == nil ? 0 : joinSide, joinRevision: joinRevision, previewSide: previewSide, previewRevision: previewRevision, beRevision: beRevision, tpDistance: Double(tpDistance) ?? 0, slDistance: Double(slDistance) ?? 0, tpEnabled: paperState["live_initial_scope"] as? Bool != true && bracketEnabled(chartType) && protectionOption(chartType, "tp") != "off", slEnabled: paperState["live_initial_scope"] as? Bool != true && bracketEnabled(chartType) && protectionOption(chartType, "sl") != "off", tpMode: protectionOption(chartType, "mode") ?? "distance", slMode: protectionOption(chartType, "slMode") ?? "distance", templateRevision: templateRevision, onBE: { beApplied = $0 }, onEntry: { entryReference.updateFromChart($0) }, paperState: paperState.merging(["recover_price_entry": canRecoverPriceEntry, "ready_price_request": paperEnabled && !paperBusy && readyPriceRequest?.group == (paperState["group_id"] as? String) ? readyPriceRequest?.id ?? "" : "", "enabled": paperEnabled, "busy": paperBusy, "chart_only": false, "webEntryDrag": true, "web_account_epoch": store.trading.accountEpoch ?? "", "adjustment_quantity": adjustmentQuantity, "quantity_limit": quantityLimit, "submit_revision": submitRevision, "preview_tif": previewTIF]) { _, new in new }, conID: chartID ?? 0, onPaper: paperAction, onHistory: requestHistory)
                .clipShape(RoundedRectangle(cornerRadius: 12))
            ZStack {
                ChartStatusControl(text: chartStatusText, highlighted: paperEnabled, hasNotice: !chartNotices.isEmpty || (quoteStatusCID == chartID && !quoteStatusMessage.isEmpty)) {
                    showChartStatus = true
                }
                // Reserve equal space for both side controls; long text truncates before them.
                .padding(.horizontal, 88)
                HStack(spacing: 8) {
                    if !fullScreen {
                        Button { tradingPanelCollapsed.toggle() } label: {
                            Image(systemName: tradingPanelCollapsed ? "chevron.up" : "chevron.down")
                                .font(.system(size: 12, weight: .medium))
                                .frame(width: 24, height: 18)
                                .overlay(RoundedRectangle(cornerRadius: 3).stroke(.secondary.opacity(0.5), lineWidth: 1))
                                .frame(width: 36, height: 32).contentShape(Rectangle())
                        }.buttonStyle(.plain)
                            .accessibilityLabel(tradingPanelCollapsed ? "Show trading controls" : "Hide trading controls")
                    } else {
                        Color.clear.frame(width: 36, height: 32).accessibilityHidden(true)
                    }
                    Button { tradingLocked.toggle() } label: {
                        Image(systemName: tradingLocked ? "lock.fill" : "lock.open")
                            .foregroundStyle(tradingLocked ? Color.orange : Color.secondary)
                            .frame(width: 36, height: 32).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                        .accessibilityLabel(tradingLocked ? "Unlock trading" : "Lock trading")
                        .accessibilityValue(tradingLocked ? "Locked" : "Unlocked")
                    Spacer(minLength: 0)
                    Button { showDisplaySettings = true } label: {
                        Image(systemName: "gearshape").frame(width: 36, height: 32)
                    }.buttonStyle(.plain).accessibilityLabel("Chart display")
                    Button { tradingSoundsEnabled.toggle(); if !tradingSoundsEnabled { tradeSounds.stop() } } label: {
                        Image(systemName: tradingSoundsEnabled ? "speaker.wave.2" : "speaker.slash").frame(width: 36, height: 32)
                    }.buttonStyle(.plain).accessibilityLabel(tradingSoundsEnabled ? "Mute trading sounds" : "Enable trading sounds")
                }
            }
            Group {
            if !fullScreen && !tradingPanelCollapsed && store.chartTradingAvailable {
                HStack {
                    Menu {
                        Picker("Orders", selection: Binding(get: { selectedOrderGroup }, set: selectOrderGroup)) {
                            Text("Original order").tag("")
                            ForEach((paperState["group_choices"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String }.filter { !$0.isEmpty }, id: \.self) { id in
                                Text("Order · " + String(id.suffix(6))).tag(id)
                            }
                            if !selectedOrderGroup.isEmpty && !(paperState["group_choices"] as? [[String: Any]] ?? []).contains(where: { $0["id"] as? String == selectedOrderGroup }) {
                                Text("New order draft").tag(selectedOrderGroup)
                            }
                        }.labelsHidden()
                        if positionSize > 0 {
                            Divider()
                            Button("Manage TP / SL") {
                                positionProtectionState = paperState; positionProtectionCID = chartID; showPositionProtection = true
                            }.disabled(!paperEnabled || paperBusy || paperState["protection_manageable"] as? Bool != true)
                        }
                    } label: {
                        HStack(spacing: 6) {
                            Group { if selectedOrderGroup.isEmpty { Text("Original order") } else { Text("Order · \(String(selectedOrderGroup.suffix(6)))") } }
                            Image(systemName: "chevron.down").font(.caption)
                        }
                    }
                    Spacer()
                    Button { newIndependentOrder() } label: {
                        Label("New order", systemImage: "plus")
                    }.disabled(paperState["known"] as? Bool == nil)
                }.disabled(paperBusy || store.trading.busy)
            }
            if !fullScreen && !tradingPanelCollapsed {
            HStack(spacing: 8) {
                TextField(chartType == "STK" ? "Shares" : "Contracts", text: Binding(get: { quantity }, set: { quantity = $0 })).keyboardType(chartType == "STK" ? .decimalPad : .numberPad)
                    .multilineTextAlignment(.center).textFieldStyle(.roundedBorder).frame(width: 48).disabled(liveInitialScope || paperActive)
                Stepper(chartType == "STK" ? "Shares" : "Contracts", value: Binding(get: { max(1, Int(validQuantity)) }, set: { quantity = String($0) }), in: 1...quantityLimit).labelsHidden().disabled(liveInitialScope || paperActive)
                Spacer(minLength: 0)
                if validEntry == 0 {
                    Button { entry = String(((packet["bars"] as? [[String: Any]])?.last?["close"] as? Double) ?? position.market_price ?? 0) } label: { Image(systemName: "plus.circle").frame(minWidth: 32, minHeight: 44) }.accessibilityLabel("Entry reference")
                }
                Picker("Entry type", selection: $entryType) {
                    Text("LMT").tag("LMT"); Text("STP").tag("STP").disabled(liveInitialScope || previewTIF == "OVERNIGHT" || paperState["tif"] as? String == "OVERNIGHT")
                }.pickerStyle(.segmented).frame(maxWidth: 140)
            }
            if !paperActive {
                HStack(spacing: 8) {
                    ForEach([1, 2, 3, 4].filter { $0 <= quantityLimit }, id: \.self) { value in
                        Button { quantity = String(value) } label: { Text(String(value)).frame(maxWidth: .infinity, minHeight: 30) }
                            .tint(Int(quantity) == value ? .blue : .secondary)
                    }
                }.disabled(paperBusy)
            }
            HStack(spacing: 10) {
                VStack(spacing: 6) {
                    Button { showInfo = true } label: { Image(systemName: "info.circle").frame(width: 28, height: 30) }.accessibilityLabel("Chart details")
                    Button { templateType = chartType; showTemplate = true } label: { Image(systemName: "slider.horizontal.3").frame(width: 28, height: 30) }.accessibilityLabel("TP / SL template")
                }
                VStack(spacing: 6) {
                    if positionSize == 0 {
                    HStack(spacing: 8) {
                        Button { makePreview(side: 1) } label: { Text("Buy").frame(maxWidth: .infinity, minHeight: 30) }.tint(.blue).overlay(RoundedRectangle(cornerRadius: 8).stroke(chartType == "OPT" && midDirectionSelected && previewSide == 1 ? Color.blue : Color.clear, lineWidth: 2))
                        Button { makePreview(side: -1) } label: { Text("Sell").frame(maxWidth: .infinity, minHeight: 30) }.tint(.red).overlay(RoundedRectangle(cornerRadius: 8).stroke(chartType == "OPT" && midDirectionSelected && previewSide == -1 ? Color.red : Color.clear, lineWidth: 2))
                    }.disabled(paperBusy || (paperActive && paperState["can_preview_new_entry"] as? Bool != true))
                    if chartType == "OPT" {
                        Button { joinMid() } label: { Text("Join Mid").frame(maxWidth: .infinity, minHeight: 30) }
                            .tint(.primary).disabled(joinMidPrice == nil || !paperEnabled || paperBusy || paperActive || tradingLocked)
                            .accessibilityHint(midDirectionSelected ? "Submit selected direction at midpoint" : "Choose Buy or Sell first")
                    } else {
                    HStack(spacing: 8) {
                        Button { join("bid") } label: { Text("Join Bid").frame(maxWidth: .infinity, minHeight: 30) }.tint(.green).disabled(joinPrice("bid") == nil || !paperEnabled || paperBusy || paperActive)
                        Button { join("ask") } label: { Text("Join Ask").frame(maxWidth: .infinity, minHeight: 30) }.tint(Color(red: 239.0 / 255, green: 144.0 / 255, blue: 144.0 / 255)).disabled(joinPrice("ask") == nil || !paperEnabled || paperBusy || paperActive)
                    }
                    }
                    }
                    if positionSize > 0 {
                    HStack(spacing: 8) {
                        Button { adjustmentAction = "add"; adjustmentQuantity = 1; adjustmentRef = paperState["order_ref"] as? String ?? ""; adjustmentCID = chartID; showAdjustment = true } label: { Text("Add").frame(minWidth: 0, maxWidth: .infinity, minHeight: 30).overlay { PositionActionFlow(color: .blue) } }
                            .tint(.blue).disabled(!paperEnabled || paperBusy || !canAdd || positionSize == 0)
                        Button { adjustmentAction = "trim"; adjustmentQuantity = 1; adjustmentRef = paperState["order_ref"] as? String ?? ""; adjustmentCID = chartID; showAdjustment = true } label: { Text("Trim").frame(minWidth: 0, maxWidth: .infinity, minHeight: 30).overlay { PositionActionFlow(color: .purple) } }
                            .tint(.purple).disabled(!paperEnabled || paperBusy || !canTrim || positionSize == 0)
                        Button {
                            if paperEnabled {
                                paperAction(["action": "be", "expected_ref": paperState["order_ref"] ?? "",
                                             "expected_snapshot": paperState["edit_snapshot"] ?? ""])
                            } else { beRevision += 1 }
                        } label: {
                            Text(verbatim: createsOptionStop ? "BE · GTC" : "BE")
                                .lineLimit(1).minimumScaleFactor(0.7)
                                .frame(minWidth: 0, maxWidth: .infinity, minHeight: 30)
                                .overlay { PositionActionFlow(color: .purple) }
                        }.tint(.purple).disabled(breakEvenUnavailable)
                            .accessibilityLabel(Text(verbatim: createsOptionStop ? localizedLabel("New BE stop · STP GTC", locale: locale) : "BE"))
                    }
                    Button { if paperEnabled { paperAction(["action": "close", "expected_ref": paperState["order_ref"] ?? ""]) } else if validEntry > 0 { entry = "0" } else { showClosePreview = true } } label: { Text(verbatim: localizedLabel(chartType == "OPT" && positionSize > 0 ? "Close · Mid GTC" : "Close Position", locale: locale)).font(.system(size: 14, weight: .semibold)).lineLimit(1).minimumScaleFactor(0.65).frame(minWidth: 0, maxWidth: .infinity, minHeight: 30) }.tint(.orange).disabled(paperBusy || paperState["close_allowed"] as? Bool == false || (paperState["position_only"] as? Bool == true && paperState["position_manageable"] as? Bool != true) || paperState["closing"] as? Bool == true || (store.chartTradingAvailable ? (!paperEnabled || !paperActive) : validEntry <= 0))
                    }
                }.font(.system(size: 13, weight: .semibold))
            }.buttonStyle(.bordered)
            }
            }.disabled(tradingLocked)
        }.padding(.horizontal, 12).padding(.bottom, 8)
        .navigationTitle(chartSymbol).navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) {
                HStack(spacing: 8) {
                    Text(verbatim: chartSymbol).font(.headline).lineLimit(1).truncationMode(.middle)
                    TimelineView(.periodic(from: .now, by: 1)) { clock in
                        let change = visible && phase == .active && loadedChartKey == cacheKey ? ChartDailyChange.percent(
                            packet: packet, conID: chartID, epoch: store.trading.accountEpoch,
                            backend: store.address, received: received, reference: dailyChangeReference, now: clock.date) : nil
                        Text(verbatim: ChartDailyChange.text(change))
                            .font(.subheadline.weight(.semibold)).monospacedDigit().fixedSize()
                            .foregroundStyle(dailyChangeColor(change))
                            .accessibilityLabel("Daily change: " + ChartDailyChange.text(change))
                    }
                }
            }
        }
        .toolbar(fullScreen ? .hidden : .visible, for: .navigationBar, .tabBar)
        .modifier(KeyboardDismissal())
        .sheet(isPresented: $showSymbols) {
            ChartInstrumentPicker(current: currentInstrument, canSelect: !paperBusy && !store.trading.busy) { instrument in
                guard !paperBusy && !store.trading.busy else { return }
                selectedContract = instrument.contract; previewTIF = "DAY"; showQuantityEditor = false
                entry = "0"; beApplied = false; paperState = [:]; paperMessage = nil
                showSymbols = false
            }
        }
        .alert(item: $positionReview) { review in
            let price = review.price.formatted(.number.precision(.fractionLength(0...8)))
            let size = abs(review.position).formatted()
            let title: String, message: String
            let side = localizedLabel(review.position > 0 ? "Sell" : "Buy", locale: locale)
            switch review.kind {
            case .close:
                title = localizedLabel(review.optionMid ? "Close at Mid · LMT GTC" : "Review close limit", locale: locale)
                message = "\(side) \(size) \(review.symbol) @ \(price)"
            case .breakEven:
                title = localizedLabel(review.createsOptionStop ? "New BE stop · STP GTC" : "Review break-even stop", locale: locale)
                message = "\(side) \(size) \(review.symbol) · \(localizedLabel("Stop", locale: locale)) @ \(price)"
            case .cancelEntry:
                title = "Cancel working entry?"; message = "\(review.symbol) · Entry @ \(price)"
            }
            return Alert(title: Text(verbatim: title), message: Text(verbatim: message),
                         primaryButton: .default(Text("Confirm")) { confirmPositionReview(review) },
                         secondaryButton: .cancel(Text("Discard")))
        }
        .alert("Close Position · Preview", isPresented: $showClosePreview) {
            Button("Done", role: .cancel) { }
        } message: {
            Text("This will close the current symbol when live chart trading is enabled. No order has been sent; your position is unchanged.")
        }
        .sheet(isPresented: $showQuantityEditor) {
            NavigationStack {
                Form {
                    Group {
                        Section("Order settings") {
                            TextField("Price", text: $editPrice).keyboardType(.decimalPad)
                            Picker("Time in force", selection: $editTIF) {
                                Text("DAY").tag("DAY")
                                Text("GTC").tag("GTC")
                                if editAllowedTIFs.contains("OVERNIGHT") { Text("OVT").tag("OVERNIGHT") }
                            }
                            if removingProtection {
                                Text("OVT uses an overnight limit order without TP/SL. No TP/SL protection is attached to an OVT entry.").font(.caption).foregroundStyle(.orange)
                                Toggle("Confirm OVT without TP/SL", isOn: $confirmRemoveProtection)
                            } else if editingExistingOrder, editOriginal != nil, editTIF != "OVERNIGHT" {
                                Text("Changes apply to the original order.").font(.caption).foregroundStyle(.secondary)
                            } else if editingExistingOrder {
                                Text("Quantity or time-in-force changes cancel and replace the unfilled order. Queue priority resets.").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    Section("Quantity") {
                        TextField("Quantity", text: $quantityDraft).keyboardType(.numberPad)
                            .font(.title2).multilineTextAlignment(.center)
                        HStack {
                            Button { quantityDraft = String(max(1, (Int(quantityDraft) ?? 1) - 1)) } label: { Image(systemName: "minus").font(.system(size: 18, weight: .medium)).frame(width: 22, height: 22).frame(maxWidth: .infinity, minHeight: 36) }
                            Button { quantityDraft = String(min(quantityLimit, (Int(quantityDraft) ?? 0) + 1)) } label: { Image(systemName: "plus").font(.system(size: 18, weight: .medium)).frame(width: 22, height: 22).frame(maxWidth: .infinity, minHeight: 36) }
                        }.buttonStyle(.bordered)
                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())]) {
                            ForEach(chartType == "STK" ? [1, 5, 25, 100, 500, 1000] : [1, 2, 3, 5, 8, 10], id: \.self) { value in
                                Button { quantityDraft = String(value) } label: { Text(value.formatted()).frame(maxWidth: .infinity) }.buttonStyle(.bordered).disabled(value > quantityLimit)
                            }
                        }
                        HStack {
                            Button("Clear") { quantityDraft = "" }
                            Spacer()
                            Button("Reset") { quantityDraft = quantity }
                        }
                        Text("1–\(quantityLimit)").font(.caption).foregroundStyle(.secondary)
                    }


                }.navigationTitle(editingExistingOrder ? "Edit order" : "Order settings").navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) { Button("Cancel") { showQuantityEditor = false } }
                        ToolbarItem(placement: .confirmationAction) { Button("Apply") {
                            if let value = validQuantityDraft, !paperBusy {
                                if editingExistingOrder {
                                    guard entryEditable, !removingProtection || confirmRemoveProtection, let price = Double(editPrice), price.isFinite, price > 0 else { return }
                                    var request: [String: Any] = ["action": "edit_entry", "quantity": value, "price": price, "tif": editTIF, "expected_ref": editOrderRef, "expected_snapshot": editSnapshot, "confirm_remove_protection": confirmRemoveProtection]
                                    request["original_entry"] = editOriginal
                                    paperAction(request)
                                } else {
                                    guard !paperActive, !removingProtection || confirmRemoveProtection else { return }
                                    quantity = String(value); previewTIF = editTIF
                                    if let price = Double(editPrice), price.isFinite, price > 0 { entry = String(price) }
                                }
                                showQuantityEditor = false
                            }
                        }.disabled(validQuantityDraft == nil || (Double(editPrice).map { !$0.isFinite || $0 <= 0 } ?? true) || (editingExistingOrder && (!entryEditable || paperState["order_ref"] as? String != editOrderRef)) || (!editingExistingOrder && paperActive) || (removingProtection && !confirmRemoveProtection) || paperBusy) }
                    }
            }.presentationDetents([.large])
        }
        .confirmationDialog(localizedLabel(protectionCancelRole.map { "Cancel " + $0.uppercased() + "?" } ?? "Cancel both TP and SL?", locale: locale), isPresented: Binding(get: { protectionCancelRef != nil }, set: { if !$0 { protectionCancelRef = nil } }), titleVisibility: .visible) {
            Button(localizedLabel(protectionCancelRole.map { "Remove " + $0.uppercased() + "; keep position" } ?? "Remove TP/SL; keep position", locale: locale), role: .destructive) {
                guard let ref = protectionCancelRef, protectionCancelCID == chartID, paperState["order_ref"] as? String == ref else { return }
                var request: [String: Any] = ["action": "cancel_protection", "expected_ref": ref, "confirm_remove_protection": true]
                if let role = protectionCancelRole { request["role"] = role }
                paperAction(request)
                protectionCancelRef = nil
            }
        } message: { Text(protectionCancelRole == "tp" ? "Only ordinary TP exits will be canceled. Trim / Close plans and SL remain." : "The selected exits will be canceled. Your position remains open. Check remaining orders after cancellation.") }
        .sheet(isPresented: $showAdjustment) {
            NavigationStack {
                Form {
                    Text("Current position: \(positionSize)")
                    HStack {
                        TextField("Quantity", value: $adjustmentQuantity, format: .number.grouping(.never)).keyboardType(.numberPad)
                        Stepper("Quantity", value: $adjustmentQuantity, in: 1...max(1, adjustmentLimit)).labelsHidden()
                    }
                    if chartType == "FUT" { Text("Futures use one protected bracket per contract. Add creates new brackets. Trim exits selected contracts at bid/ask while keeping every other bracket unchanged.").font(.caption) }
                    else if ["OPT", "STK"].contains(chartType) { Text("Quick Add, Trim and Close use fresh midpoint limits. Prices selected on the chart are preserved. Orders do not automatically follow quotes; immediate fill is not guaranteed.").font(.caption) }
                    else { Text("Add uses a market order; Trim uses a quote-limit order. TP/SL is not added automatically.").font(.caption) }
                    Button(adjustmentAction == "trim" ? "Trim position" : "Add to position") {
                        guard adjustmentAllowed, adjustmentCID == chartID, adjustmentRef == paperState["order_ref"] as? String else { return }
                        showAdjustment = false
                        paperAction(["action": adjustmentAction, "quantity": adjustmentQuantity, "expected_ref": adjustmentRef, "expected_position": paperState["position"] ?? 0])
                    }.disabled(!adjustmentAllowed || adjustmentCID != chartID || adjustmentRef != paperState["order_ref"] as? String || adjustmentQuantity < 1 || adjustmentLimit < adjustmentQuantity)
                }.navigationTitle(adjustmentAction == "trim" ? "Trim" : "Add")
                    .toolbar { Button("Cancel") { showAdjustment = false } }
            }.presentationDetents([.medium])
        }
        .sheet(isPresented: $showIndicatorSettings) { indicatorSettings }
        .sheet(isPresented: $showChartStatus) {
            NavigationStack {
                Form {
                    ChartTradingStatusSections(text: chartStatusText, state: paperState,
                        hasPreview: hasOrderPreview, viewingHistory: viewingInactiveDayOrder)
                    Section("Market data") {
                        if quoteStatusCID == chartID, !quoteStatusMessage.isEmpty { NoticeText(quoteStatusMessage) }
                        TimelineView(.periodic(from: .now, by: 1)) { time in
                            NoticeText(received.map { time.date.timeIntervalSince($0) > 3 } == true ? "Chart updates paused · verify connection" : notice)
                        }
                        if !historyNotice.isEmpty { NoticeText(historyNotice) }
                        if let emaHistoryNotice { NoticeText(emaHistoryNotice) }
                    }
                    if !chartNotices.isEmpty {
                        Section("Trading notices") {
                            ForEach(Array(chartNotices.enumerated()), id: \.offset) { _, message in
                                NoticeText(message)
                            }
                        }
                    }
                }.navigationTitle("Chart status").navigationBarTitleDisplayMode(.inline)
                    .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { showChartStatus = false } } }
            }.presentationDetents([.medium, .large])
        }
        .sheet(isPresented: $showDisplaySettings) {
            NavigationStack {
                Form {
                    Section("General") {
                        Toggle("No overlapping labels", isOn: $noOverlappingLabels)
                        Toggle("Plus button", isOn: $showPlusButton)
                        Toggle("Price line", isOn: $showPriceLine)
                        Toggle("One-click trading", isOn: $oneClickTrading)
                        Text("Submit supported chart actions immediately, including price drags and standalone entry quantity changes. Attached-order changes keep their existing review.").font(.caption).foregroundStyle(.secondary)
                    }
                    Section("Positions") {
                        Toggle("Positions", isOn: $showHoldings)
                        Toggle("Order and TP/SL extension lines", isOn: $showOrderExtensionLines)
                    }
                    Section("Profit and loss value") {
                        Toggle("Show P&L", isOn: Binding(get: { showHoldings && showProfit }, set: { showProfit = $0 }))
                        Toggle("Position P&L", isOn: Binding(get: { showHoldings && showProfit && showPositionProfit }, set: { showPositionProfit = $0 })).disabled(!showProfit || !showHoldings)
                        Picker("Position P&L unit", selection: $positionProfitUnit) {
                            Text("Money").tag("money"); Text("Percent").tag("percent"); Text("Ticks").tag("ticks")
                        }.disabled(!showProfit || !showHoldings || !showPositionProfit)
                        Toggle("Brackets", isOn: Binding(get: { showHoldings && showProfit && showBracketProfit }, set: { showBracketProfit = $0 })).disabled(!showProfit)
                        Picker("Bracket P&L unit", selection: $bracketProfitUnit) {
                            Text("Money").tag("money"); Text("Ticks").tag("ticks")
                        }.disabled(!showProfit || !showBracketProfit)
                    }
                    .disabled(!showHoldings)
                    Section("Executions") {
                        Toggle("Execution marks", isOn: $showExecutions)
                        Toggle("Execution labels", isOn: $showExecutionLabels).disabled(!showExecutions)
                    }
                }.navigationTitle("Chart display").toolbar { Button("Done") { showDisplaySettings = false } }
            }.presentationDetents([.medium, .large])
        }
        .sheet(isPresented: $showPositionProtection) {
            PositionProtectionEditor(state: positionProtectionState, multiplier: ChartProtectionMath.multiplier(packet: packet) ?? 0, rules: packet["price_rules"] as? [[String: Any]] ?? []) { request in
                guard positionProtectionCID == chartID, positionProtectionState["order_ref"] as? String == paperState["order_ref"] as? String, positionProtectionState["position"] as? Double == paperState["position"] as? Double, positionProtectionState["entry"] as? Double == paperState["entry"] as? Double else { paperMessage = "Order changed; reopen TP / SL"; return }
                showPositionProtection = false; paperAction(request)
            }
        }
        .sheet(isPresented: $showTemplate) {
            NavigationStack {
                Form {
                    Picker("Asset class", selection: $templateType) {
                        Text("Stocks").tag("STK")
                        Text("Options").tag("OPT")
                        Text("Futures").tag("FUT")
                    }.pickerStyle(.segmented)
                    Section("Optional TP / SL · GTC") {
                        Text("Defaults for new orders. Existing positions are unchanged; use Manage TP / SL for current protection.").font(.caption).foregroundStyle(.secondary)
                        Toggle("Bracket", isOn: bracketToggle(templateType))
                        if bracketEnabled(templateType) {
                        Toggle("Enable TP", isOn: protectionToggle(templateType, "tp"))
                        if protectionToggle(templateType, "tp").wrappedValue {
                            Picker("TP input", selection: protectionMode(templateType)) {
                                Text("Distance").tag("distance"); Text("Target price").tag("price"); Text("Profit").tag("profit"); Text("Profit %").tag("percent")
                            }
                            distanceRow("TP", value: distanceBinding(templateType, tp: true))
                        }
                        Toggle("Enable SL", isOn: protectionToggle(templateType, "sl"))
                        if protectionToggle(templateType, "sl").wrappedValue {
                            Picker("SL input", selection: protectionMode(templateType, tp: false)) {
                                Text("Distance").tag("distance"); Text("Target price").tag("price"); Text("Loss").tag("profit"); Text("Loss %").tag("percent")
                            }
                            distanceRow("SL", value: distanceBinding(templateType, tp: false))
                        }
                        }
                        Text("Profit is the total position amount in contract currency before fees (TP gain / SL loss), rounded to the contract tick. Profit % uses the entry premium before fees.").font(.caption)
                    }
                    if validEntry > 0 && templateType == chartType && !paperActive {
                        Text("Apply updates the current preview and saves these distances for new orders.")
                        Button("Apply to preview") { templateRevision += 1; showTemplate = false }.disabled(!validTemplate)
                    } else {
                        Text(paperActive ? "These distances apply to your next order. Existing orders stay unchanged." : "These distances will be used for new orders in this asset class.")
                        Button("Save template") { showTemplate = false }.disabled(!validTemplate)
                    }
                    if !validTemplate { Text("Enter a positive value for each enabled exit.").font(.caption).foregroundStyle(.orange) }
                }.navigationTitle("TP / SL template").toolbar { Button("Done") { showTemplate = false } }
            }.presentationDetents([.medium, .large])
        }
        .sheet(isPresented: $showIntervals) {
            NavigationStack {
                List(intervals, id: \.self) { value in
                    HStack {
                        Button { interval = value; showIntervals = false } label: {
                            HStack { Text(intervalLabel(value)); Spacer(); if interval == value { Image(systemName: "checkmark") } }.contentShape(Rectangle())
                        }.buttonStyle(.plain)
                        Button {
                            var selected = favorites
                            if selected.contains(value) { selected.remove(value) } else { selected.insert(value) }
                            favoriteIntervals = intervals.filter { selected.contains($0) }.map(String.init).joined(separator: ",")
                        } label: { Image(systemName: favorites.contains(value) ? "star.fill" : "star").foregroundStyle(favorites.contains(value) ? Color.yellow : Color.secondary).frame(width: 44, height: 44) }.buttonStyle(.plain).accessibilityLabel("Favorite " + intervalLabel(value))
                    }
                }.navigationTitle("Interval").toolbar { Button("Done") { showIntervals = false } }
            }.presentationDetents([.medium, .large])
        }
        .sheet(isPresented: $showInfo) {
            NavigationStack {
                Form {
                    Section("Entry reference") { TextField("Price", text: Binding(get: { entry }, set: { entry = $0 })).keyboardType(.decimalPad) }
                    Text(paperEnabled && chartType == "OPT" ? "Choose Buy or Sell, then Join Mid to submit a limit entry at the current midpoint. The price is aligned to the contract increment. Fresh quotes are required." : paperEnabled ? "IB Paper: Join Bid / Ask submits Entry and the enabled TP / SL exits. Dragging TP / SL sends an amendment on release. New futures brackets keep protection while Trim / Close sends a limit exit at bid / ask; a moving market may leave the exit working." : "TP / SL preview only · drag the labels. No orders are sent.")
                    Text("Prices and market-data permissions come from the connected IB account.")
                    Text("ETH includes available extended-hours data. Time: New York.")
                    Text("TradingView Lightweight Charts™ · Copyright © 2025 TradingView, Inc.")
                    Link("TradingView", destination: URL(string: "https://www.tradingview.com/")!)
                }.navigationTitle("Chart details")
                    .toolbar { Button("Done") { showInfo = false } }
            }.presentationDetents([.medium, .large])
        }
        .onAppear {
            migrateProtectionDefaults()
            if !volatilityMobileDefaultApplied {
                var settings = volatilitySettings
                settings.distance = false
                volatilityBinding.wrappedValue = settings
                volatilityMobileDefaultApplied = true
            }
            if !volatilityGaugeCenterApplied {
                var settings = volatilitySettings
                if ["Bottom Left", "Bottom Right"].contains(settings.position) {
                    settings.position = "Bottom Center"
                    volatilityBinding.wrappedValue = settings
                }
                volatilityGaugeCenterApplied = true
            }
            if !barCountOpacityMigrated {
                if barCountColor.lowercased() == "#351044" { barCountColor = "#521c6e" }
                barCountOpacityMigrated = true
            }
            if !initialized {
                if resumeLast {
                    if let data = UserDefaults.standard.data(forKey: recentChartKey),
                       let record = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                       let contract = record["contract"] as? [String: Any],
                       let id = contract["con_id"] as? Int, id > 0 {
                        selectedContract = contract
                        if let saved = record["interval"] as? Int, intervals.contains(saved) { interval = saved }
                        if let saved = record["session"] as? String, ["rth", "all"].contains(saved) { session = saved }
                    } else if position.con_id == nil { showSymbols = true }
                }
                initialized = true
                rememberChart()
            }
            if !oneMinuteShortcutAdded {
                favoriteIntervals = intervals.filter { favorites.contains($0) || $0 == 1 }.map(String.init).joined(separator: ",")
                oneMinuteShortcutAdded = true
            }
            visible = true
            store.chartVisible = true
        }
        .onChange(of: cacheKey) { rememberChart() }
        .onDisappear { rememberChart(); visible = false; store.chartVisible = false }
        .task(id: "daily-change-" + context + (store.trading.accountEpoch ?? "")) {
            dailyChangeReference = nil
            guard visible, phase == .active, !store.demo, let cid = chartID,
                  let expectedEpoch = store.trading.accountEpoch, !expectedEpoch.isEmpty else { return }
            let expectedContext = context, backend = store.address
            while !Task.isCancelled {
                do {
                    let result = try await store.trading.get("api/portfolio/chart-reference/\(cid)", base: backend,
                        query: [URLQueryItem(name: "epoch", value: expectedEpoch)])
                    try Task.checkCancellation()
                    guard context == expectedContext, store.trading.accountEpoch == expectedEpoch,
                          result["con_id"] as? Int == cid else { return }
                    if let close = result["previous_close"] as? Double, close.isFinite, close > 0 {
                        dailyChangeReference = .init(conID: cid, epoch: expectedEpoch, backend: backend, close: close, received: .now)
                    } else { dailyChangeReference = nil }
                } catch { if Task.isCancelled { return } }
                do { try await Task.sleep(for: .seconds(15)) } catch { return }
            }
        }
        .task(id: "moonshine-" + String(describing: moonshineAccount) + String(visible && phase == .active)) {
            moonshineRules.select(moonshineAccount)
            guard visible, phase == .active, !store.demo else { return }
            while !Task.isCancelled {
                await moonshineRules.refresh()
                do { try await Task.sleep(for: .seconds(10)) } catch { return }
            }
        }
        .task(id: "volatility-" + volatilityRequestKey) {
            volatilityData = [:]; volatilityContext = ""
            guard visible, phase == .active, !store.demo, expandedIndicatorsActive, volatilitySettings.channels, volatilityFamily != nil, let cid = chartID else { return }
            let key = volatilityRequestKey
            while !Task.isCancelled {
                var delay = 2.0
                if !(packet["bars"] as? [[String: Any]] ?? []).isEmpty {
                    do {
                        let result = try await store.trading.get("api/portfolio/chart-volatility/\(cid)", base: store.address, query: [URLQueryItem(name: "source", value: volatilitySource)])
                        try Task.checkCancellation()
                        guard key == volatilityRequestKey, result["con_id"] as? Int == cid else { return }
                        volatilityData = result; volatilityContext = key
                        delay = result["status"] as? String == "waiting" ? 2 : 10
                    } catch {
                        if Task.isCancelled { return }
                        delay = 10
                    }
                }
                do { try await Task.sleep(for: .seconds(delay)) } catch { return }
            }
        }
        .task(id: "ema-" + emaRequestKey) {
            emaFrames = [:]; emaFrameContext = ""; emaHistoryNotice = nil
            guard visible, phase == .active, !store.demo, let cid = chartID else { return }
            let requestKey = emaRequestKey
            let historyKey = emaCacheKey
            if let cached = RecentStockCharts.load(historyKey)?.1["frames"] as? [String: Any] {
                emaFrames = cached; emaFrameContext = requestKey
                emaHistoryNotice = "EMA · Cached timeframe history; refreshing"
            }
            var retryDelay = 1.0
            let recoveryStarted = Date()
            while !Task.isCancelled {
                do {
                    let result = try await store.trading.get("api/portfolio/chart-ema/\(cid)", base: store.address, query: [URLQueryItem(name: "frames", value: requestedEMAFrames.map(String.init).joined(separator: ",")), URLQueryItem(name: "session", value: session)])
                    try Task.checkCancellation()
                    guard requestKey == emaRequestKey, result["con_id"] as? Int == cid else { return }
                    let incoming = result["frames"] as? [String: Any] ?? [:]
                    for (frame, value) in incoming {
                        if let bars = value as? [[String: Any]], !bars.isEmpty { emaFrames[frame] = bars }
                    }
                    emaFrameContext = requestKey
                    if incoming.values.contains(where: { ($0 as? [[String: Any]])?.isEmpty == false }) {
                        RecentStockCharts.save(["frames": emaFrames], key: historyKey)
                    }
                    retryDelay = requestedEMAFrames.allSatisfy { (incoming[String($0)] as? [[String: Any]])?.isEmpty == false } ? 10 : min(5, retryDelay * 2)
                    emaHistoryNotice = requestedEMAFrames.contains { (incoming[String($0)] as? [[String: Any]])?.isEmpty != false } ? "EMA · Waiting for fresh timeframe history" : nil
                } catch {
                    if Task.isCancelled { return }
                    retryDelay = min(30, max(2, retryDelay * 2))
                    if !requestedEMAFrames.isEmpty {
                        let cached = requestedEMAFrames.allSatisfy { (emaFrames[String($0)] as? [[String: Any]])?.isEmpty == false }
                        emaHistoryNotice = cached && Date().timeIntervalSince(recoveryStarted) < 15
                            ? "EMA · Cached timeframe history; refreshing"
                            : "EMA · Timeframe history unavailable; retrying"
                    }
                }
                do { try await Task.sleep(for: .seconds(retryDelay)) } catch { return }
            }
        }
        .task(id: "executions-" + context) {
            accountExecutions = []; executionCID = nil
            guard visible, phase == .active, !store.demo, let cid = chartID else { return }
            while !Task.isCancelled {
                do {
                    let result = try await store.trading.get("api/portfolio/chart-executions/\(cid)", base: store.address)
                    try Task.checkCancellation()
                    guard chartID == cid, result["con_id"] as? Int == cid else { return }
                    accountExecutions = result["executions"] as? [[String: Any]] ?? []
                    executionCID = cid
                } catch { if Task.isCancelled { return } }
                do { try await Task.sleep(for: .seconds(15)) } catch { return }
            }
        }
        .onChange(of: chartID) { _, _ in selectOrderGroup("") }
        .onChange(of: store.accountModeLabel) { _, _ in selectOrderGroup("") }
        .onChange(of: store.trading.accountEpoch) { _, _ in
            tradingLocked = true
            selectOrderGroup("")
        }
        .task(id: "paper-" + context + selectedOrderGroup + String(store.chartTradingAvailable)) {
            paperState = [:]; paperReceived = nil
            guard visible, phase == .active, store.chartTradingAvailable, let cid = chartID else { return }
            let requestedGroup = selectedOrderGroup
            while !Task.isCancelled {
                do {
                    let recoveryMessage = await store.trading.reconcilePaper(base: store.address, conID: cid, groupID: requestedGroup)
                    try Task.checkCancellation()
                    guard chartID == cid, selectedOrderGroup == requestedGroup else { return }
                    if !paperBusy, let recoveryMessage { paperMessage = recoveryMessage }
                    let state = try await store.trading.get("api/portfolio/paper-chart/\(cid)", base: store.address, query: requestedGroup.isEmpty ? [] : [URLQueryItem(name: "group_id", value: requestedGroup)])
                    try Task.checkCancellation()
                    guard chartID == cid else { return }
                    guard selectedOrderGroup == requestedGroup else { return }
                    if !paperBusy { applyPaperState(state) }
                } catch {
                    if Task.isCancelled { return }
                    paperState["sync_error"] = true
                }
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
            }
        }
        .task(id: "earlier-history-" + context + (store.trading.accountEpoch ?? "")) { await loadEarlierHistory() }
        .task(id: "history-page-" + historyContext + String(historyRequestRevision)) { await loadHistoryPage() }
        .task(id: context) {
            joinReview = nil
            // Scene transitions cancel transport, not the chart or its viewport.
            // A fresh stream must validate quotes again before Join is enabled.
            received = nil
            guard visible, phase == .active else { return }
            if loadedChartKey != cacheKey {
                packet = [:]
                loadedChartKey = cacheKey
            }
            notice = "Reconnecting chart…"
            guard !store.demo else { notice = "Chart requires a connected brokerage account"; return }
            guard let conID = chartID, conID > 0 else { return }
            let requestContext = context
            let requestCacheKey = cacheKey
            let scope = PhoneChartScope(conID: conID, interval: interval, session: session, epoch: store.trading.accountEpoch)
            if packet.isEmpty, let cached = RecentStockCharts.load(requestCacheKey), scope.matches(cached.1) {
                packet = cached.1
                packet["bid"] = NSNull(); packet["ask"] = NSNull()
                // Legacy caches lack a local clock anchor; never restart an old timer.
                if packet["chart_received_at"] == nil { packet["bar_closes_at"] = NSNull() }
                notice = "Saved chart · connecting to live data"
            }
            var failures = 0
            // Fetch a finite snapshot before opening a long-lived connection. Mobile
            // networks may delay or buffer SSE even while ordinary requests work.
            var snapshotLoaded = false
            var nextStreamAttempt = Date.distantPast
            let recoveryStarted = Date()
            while !Task.isCancelled {
                do {
                    if snapshotLoaded && Date() >= nextStreamAttempt && interval < 1440 && !(interval == 480 && session == "rth") {
                        do {
                            try await store.trading.chartStream(base: store.address, conID: conID, interval: interval, marketSession: session) { result in
                                guard !Task.isCancelled, context == requestContext, scope.accepts(result, after: packet) else { return }
                                packet = retainingHistory(result); received = .now; packet["chart_received_at"] = Date().timeIntervalSince1970; failures = 0
                                RecentStockCharts.save(packet, key: requestCacheKey)
                                notice = result["message"] as? String ?? (chartType == "IND" ? result["data_notice"] as? String : nil) ?? (chartType == "OPT" ? (result["data_notice"] as? String ?? "Historical option bars · waiting for updates") : (result["status"] as? String == "live" ? "IB Last ticks · live push" : "Historical bars · waiting for IB Last ticks"))
                            }
                        } catch {
                            try Task.checkCancellation()
                            // Keep finite snapshots flowing instead of repeatedly waiting
                            // for the same broken stream. Never retry a trading write here.
                            nextStreamAttempt = Date().addingTimeInterval(30)
                        }
                    }
                    let result = try await store.trading.get("api/portfolio/stock-chart/\(conID)", base: store.address,
                        query: [URLQueryItem(name: "interval", value: String(interval)), URLQueryItem(name: "session", value: session), URLQueryItem(name: "defer_history", value: "1")])
                    try Task.checkCancellation()
                    guard context == requestContext else { return }
                    if result["status"] as? String == "loading", result["con_id"] as? Int == conID {
                        notice = "Loading chart history…"
                        failures = 0
                        try await Task.sleep(for: .seconds(0.5))
                        continue
                    }
                    guard scope.matches(result), result["bars"] is [[String: Any]] else { throw AppError.message("Invalid chart response") }
                    if (result["bars"] as? [[String: Any]])?.isEmpty == true,
                       (packet["bars"] as? [[String: Any]])?.isEmpty == false {
                        throw AppError.message("Historical stock bars unavailable; retry shortly")
                    }
                    snapshotLoaded = true
                    guard scope.accepts(result, after: packet) else { throw AppError.message("Chart stream resynchronizing") }
                    packet = retainingHistory(result); received = .now; packet["chart_received_at"] = Date().timeIntervalSince1970; failures = 0
                    RecentStockCharts.save(packet, key: requestCacheKey)
                    notice = result["message"] as? String ?? (chartType == "IND" ? result["data_notice"] as? String : nil) ?? (chartType == "OPT" ? (result["data_notice"] as? String ?? "Historical option bars · waiting for updates") : (interval >= 1440 || (interval == 480 && session == "rth")) ? "IB historical bars · chart updates" : result["status"] as? String == "live" ? "IB Last ticks · display batches ≈250ms" : "Historical bars · waiting for IB Last ticks")
                } catch {
                    guard !Task.isCancelled else { return }
                    failures = min(failures + 1, 5)
                    let message = connectionMessage(error)
                    let transientHistory = message.contains("No historical trades returned") || message.contains("cooling down") || message.contains("Historical stock bars unavailable")
                    let hasCachedBars = (packet["bars"] as? [[String: Any]])?.isEmpty == false
                    notice = transientHistory && hasCachedBars && Date().timeIntervalSince(recoveryStarted) < 15
                        ? "Saved chart · refreshing history" : message
                }
                do { try await Task.sleep(for: .seconds(failures == 0 ? (packet["status"] as? String == "live" ? 0.25 : 1) : min(10, pow(2, Double(failures - 1))))) } catch { return }
            }
        }
    }
}

// WebKit's CSS viewport can lag SwiftUI's first layout/full-screen transition.
// Forward actual native bounds, independently of market-data updates.
final class ChartViewportWebView: WKWebView {
    var viewportReady = false
    var onUsableSize: (() -> Void)?
    private var sentSize: CGSize = .zero
    override func layoutSubviews() {
        super.layoutSubviews()
        synchronizeViewport()
    }
    func synchronizeViewport(force: Bool = false) {
        let size = bounds.size
        guard viewportReady, size.width > 0, size.height > 0,
              onUsableSize != nil || force || size != sentSize else { return }
        sentSize = size
        if let deliver = onUsableSize {
            onUsableSize = nil
            deliver()
            return
        }
        evaluateJavaScript("window.setNativeViewport?.(\(size.width),\(size.height))", completionHandler: nil)
    }
}

private struct StockChartWeb: UIViewRepresentable {
    var backendAddress: String
    var executions: [[String: Any]]
    var holdings: [[String: Any]]
    var display: [String: Any]
    var drawingKey: String
    var packet: [String: Any]
    var entry: Double
    var quantity: Double
    var dark: Bool
    var entryType: String
    var joinSide: Int
    var joinRevision: Int
    var previewSide: Int
    var previewRevision: Int
    var beRevision: Int
    var tpDistance: Double
    var slDistance: Double
    var tpEnabled: Bool = true
    var slEnabled: Bool = true
    var tpMode: String = "distance"
    var slMode: String = "distance"
    var templateRevision: Int
    var onBE: (Bool) -> Void
    var onEntry: (Double) -> Void
    var paperState: [String: Any]
    var conID: Int
    var onPaper: ([String: Any]) -> Void
    var onHistory: ([String: Any]) -> Void
    func makeCoordinator() -> Coordinator { Coordinator() }
    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(context.coordinator, name: "drawingsChanged")
        config.userContentController.add(context.coordinator, name: "drawingSync")
        config.userContentController.add(context.coordinator, name: "notificationRequest")
        config.userContentController.add(context.coordinator, name: "chartReady")
        config.userContentController.add(context.coordinator, name: "entryChanged")
        config.userContentController.add(context.coordinator, name: "beState")
        config.userContentController.add(context.coordinator, name: "paperAction")
        config.userContentController.add(context.coordinator, name: "historyRequest")
        let web = ChartViewportWebView(frame: .zero, configuration: config)
        web.scrollView.isScrollEnabled = false
        web.scrollView.contentInsetAdjustmentBehavior = .never
        web.isOpaque = false
        context.coordinator.web = web
        func resource(_ name: String, _ ext: String) -> URL? {
            Bundle.main.url(forResource: name, withExtension: ext) ?? Bundle.main.url(forResource: name, withExtension: ext, subdirectory: "ChartAssets")
        }
        if let html = resource("stock-chart", "html"), let library = resource("lightweight-charts.standalone.production", "js"),
           let template = try? String(contentsOf: html, encoding: .utf8), let js = try? String(contentsOf: library, encoding: .utf8) {
            let labelJS = resource("contract-labels", "js").flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
            let drawingJS = resource("chart-drawings", "js").flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
            let alertJS = resource("chart-alerts", "js").flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
            let addJS = resource("chart-add-orders", "js").flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
            let volatilityJS = resource("chart-volatility", "js").flatMap { try? String(contentsOf: $0, encoding: .utf8) } ?? ""
            let html = template.replacingOccurrences(of: "/*LIBRARY*/", with: js)
                .replacingOccurrences(of: "</body>", with: "<script>" + labelJS + "</script><script>" + drawingJS + "</script><script>" + alertJS + "</script><script>" + addJS + "</script><script>" + volatilityJS + "</script></body>")
            web.loadHTMLString(html, baseURL: nil)
        } else { web.loadHTMLString("<p>Chart resources unavailable</p>", baseURL: nil) }
        return web
    }
    func updateUIView(_ web: WKWebView, context: Context) {
        context.coordinator.packet = packet.isEmpty ? ["bars": [], "generation": "clear", "interval": 0, "session": ""] : packet
        context.coordinator.drawingKey = drawingKey
        context.coordinator.backendAddress = backendAddress
        context.coordinator.onEntry = onEntry
        context.coordinator.onBE = onBE
        context.coordinator.onPaper = onPaper
        context.coordinator.onHistory = onHistory
        context.coordinator.config = ["executions": executions, "holdings": holdings, "display": display, "entry": entry, "quantity": quantity, "dark": dark, "entryType": entryType, "joinSide": joinSide, "joinRevision": joinRevision, "previewSide": previewSide, "previewRevision": previewRevision, "beRevision": beRevision, "tpDistance": tpDistance.isFinite ? tpDistance : 0, "slDistance": slDistance.isFinite ? slDistance : 0, "tpEnabled": tpEnabled, "slEnabled": slEnabled, "tpMode": tpMode, "slMode": slMode, "templateRevision": templateRevision, "priceRules": packet["price_rules"] ?? [], "paper": paperState, "con_id": conID, "multiplier": ChartProtectionMath.multiplier(packet: packet) ?? 0]
        context.coordinator.update()
    }
    static func dismantleUIView(_ web: WKWebView, coordinator: Coordinator) {
        web.configuration.userContentController.removeScriptMessageHandler(forName: "drawingsChanged")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "drawingSync")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "notificationRequest")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "chartReady")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "entryChanged")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "beState")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "paperAction")
        web.configuration.userContentController.removeScriptMessageHandler(forName: "historyRequest")
        web.stopLoading(); web.loadHTMLString("", baseURL: nil)
    }
    class Coordinator: NSObject, WKScriptMessageHandler {
        weak var web: WKWebView?
        var ready = false
        var backendAddress = ""
        private let drawingSession = URLSession(configuration: .ephemeral, delegate: NoRedirect(), delegateQueue: nil)
        var drawingKey = ""
        var loadedDrawingKey = ""
        var bridgeBusy = false
        var bridgePending = false
        var packetDelivery = ChartPacketDelivery()
        var packet: [String: Any] = [:]
        var config: [String: Any] = [:]
        var onEntry: ((Double) -> Void)?
        var onBE: ((Bool) -> Void)?
        var onPaper: (([String: Any]) -> Void)?
        var onHistory: (([String: Any]) -> Void)?
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            if message.name == "notificationRequest", let body = message.body as? [String: Any],
               let requestID = body["requestID"] as? String, let path = body["path"] as? String,
               path.range(of: #"^(alerts/([0-9]+(/clear-history)?|[a-fA-F0-9-]+/(stop|price))|bark(/test)?)$"#, options: .regularExpression) != nil,
               let method = body["method"] as? String, ["GET", "POST"].contains(method),
               let base = URL(string: backendAddress), base.scheme == "https", base.host != nil {
                var request = URLRequest(url: base.appendingPathComponent("api/notifications/" + path), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
                request.httpMethod = method
                request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
                request.setValue(body["epoch"] as? String ?? "", forHTTPHeaderField: "X-Wheel-Account-Epoch")
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                if method == "POST", let payload = body["body"] as? [String: Any] { request.httpBody = try? JSONSerialization.data(withJSONObject: payload) }
                drawingSession.dataTask(with: request) { [weak self] data, response, error in
                    var reply: [String: Any] = ["requestID": requestID]
                    let value = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
                    if error == nil, (response as? HTTPURLResponse)?.statusCode == 200 { reply["value"] = value ?? [:] }
                    else { reply["error"] = value?["error"] as? String ?? "Request failed. Check saved alerts before retrying." }
                    guard let data = try? JSONSerialization.data(withJSONObject: reply), let json = String(data: data, encoding: .utf8) else { return }
                    DispatchQueue.main.async { self?.web?.evaluateJavaScript("window.receiveNotificationReply?.(\(json))", completionHandler: nil) }
                }.resume()
                return
            }
            if message.name == "drawingSync", let body = message.body as? [String: Any], let requestID = body["requestID"] as? String, let cid = body["cid"] as? Int, cid > 0,
               let operations = body["operations"] as? [[String: Any]], let base = URL(string: backendAddress), base.scheme == "https", base.host != nil {
                var request = URLRequest(url: base.appendingPathComponent("api/chart-drawings/\(cid)"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 12)
                request.httpMethod = operations.isEmpty ? "GET" : "POST"
                request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                if !operations.isEmpty { request.httpBody = try? JSONSerialization.data(withJSONObject: ["operations": operations]) }
                drawingSession.dataTask(with: request) { [weak self] data, response, error in
                    var reply: [String: Any] = ["requestID": requestID]
                    if error == nil, (response as? HTTPURLResponse)?.statusCode == 200, let data, let value = try? JSONSerialization.jsonObject(with: data) { reply["value"] = value }
                    else { reply["error"] = "Drawing sync will retry" }
                    guard let data = try? JSONSerialization.data(withJSONObject: reply), let json = String(data: data, encoding: .utf8) else { return }
                    DispatchQueue.main.async { self?.web?.evaluateJavaScript("window.receiveDrawingSync?.(\(json))", completionHandler: nil) }
                }.resume()
                return
            }
            if message.name == "drawingsChanged", let value = message.body as? [String: Any],
               let data = try? JSONSerialization.data(withJSONObject: value), data.count < 2_000_000 {
                // A queued WebKit message may arrive after the native chart has switched.
                // Persist against the originating chart, never the new selection.
                let sourceKey = value["key"] as? String ?? loadedDrawingKey
                guard !sourceKey.isEmpty else { return }
                UserDefaults.standard.set(data, forKey: "chartDrawings-" + sourceKey)
                if let styles = value["toolStyles"] as? [String: Any], let stylesData = try? JSONSerialization.data(withJSONObject: styles) { UserDefaults.standard.set(stylesData, forKey: "chartToolStylesV1") }
                if let favorites = value["favorites"] as? [String] { UserDefaults.standard.set(favorites, forKey: "chartDrawingFavorites") }
                if let order = value["order"] as? [String] { UserDefaults.standard.set(order, forKey: "chartDrawingOrder") }
                if let magnet = value["magnet"] as? String { UserDefaults.standard.set(magnet, forKey: "chartDrawingMagnet") }
                if let collapsed = value["collapsed"] as? Bool { UserDefaults.standard.set(collapsed, forKey: "chartDrawingCollapsed") }
            } else if message.name == "paperAction", let body = message.body as? [String: Any] { onPaper?(body)
            } else if message.name == "historyRequest", let body = message.body as? [String: Any] { onHistory?(body)
            } else if message.name == "beState", let applied = message.body as? Bool { onBE?(applied)
            } else if message.name == "entryChanged", let price = message.body as? Double, price.isFinite, price >= 0 {
                onEntry?(price)
            } else if message.name == "chartReady" {
                ready = true
                (web as? ChartViewportWebView)?.viewportReady = true
                update()
            }
        }
        func update() {
            guard ready else { return }
            if bridgeBusy { bridgePending = true; return }
            if drawingKey != loadedDrawingKey {
                var value: [String: Any] = [:]
                if let data = UserDefaults.standard.data(forKey: "chartDrawings-" + drawingKey),
                   let saved = try? JSONSerialization.jsonObject(with: data) as? [String: Any] { value = saved }
                if let stylesData = UserDefaults.standard.data(forKey: "chartToolStylesV1"), let styles = try? JSONSerialization.jsonObject(with: stylesData) as? [String: Any] { value["toolStyles"] = styles }
                if let favorites = UserDefaults.standard.stringArray(forKey: "chartDrawingFavorites") { value["favorites"] = favorites }
                if let order = UserDefaults.standard.stringArray(forKey: "chartDrawingOrder") { value["order"] = order }
                if let magnet = UserDefaults.standard.string(forKey: "chartDrawingMagnet") { value["magnet"] = magnet }
                if let collapsed = UserDefaults.standard.object(forKey: "chartDrawingCollapsed") as? Bool { value["collapsed"] = collapsed }
                if let data = try? JSONSerialization.data(withJSONObject: ["key": drawingKey, "value": value]), let json = String(data: data, encoding: .utf8) {
                    let restoringKey = drawingKey
                    bridgeBusy = true
                    web?.evaluateJavaScript("window.configureDrawings(\(json)); true") { [weak self] result, error in
                        guard let self else { return }
                        self.bridgeBusy = false
                        guard error == nil, result as? Bool == true else { return }
                        self.loadedDrawingKey = restoringKey
                        self.update()
                    }
                    return
                }
            }
            guard let web = web as? ChartViewportWebView else { return }
            // A hidden WKWebView can discard the pending snapshot if a later
            // delta overwrites it. Send the accumulated state at the first layout.
            guard web.bounds.width > 0, web.bounds.height > 0 else {
                web.onUsableSize = { [weak self] in self?.update() }
                return
            }
            web.onUsableSize = nil
            var delivery = packetDelivery
            let outgoing = delivery.outgoing(packet)
            // Initial settings, cached bars and native dimensions enter JS together.
            // Do not display bars using a previous frame's formatter or canvas size.
            let state: [String: Any] = ["config": config, "packet": outgoing,
                                        "width": web.bounds.width, "height": web.bounds.height]
            guard let data = try? JSONSerialization.data(withJSONObject: state),
                  let json = String(data: data, encoding: .utf8) else { return }
            packetDelivery = delivery
            bridgeBusy = true
            web.evaluateJavaScript("window.applyChartState(\(json))") { [weak self] _, error in
                guard let self else { return }
                self.bridgeBusy = false
                if error != nil { self.packetDelivery.reset() }
                if self.bridgePending { self.bridgePending = false; self.update() }
            }
        }
    }
}


private struct PositionProtectionEditor: View {
    @Environment(\.locale) private var locale
    let state: [String: Any]
    let multiplier: Double
    let rules: [[String: Any]]
    let apply: ([String: Any]) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var tpEnabled = false
    @State private var slEnabled = false
    @State private var tp = ""
    @State private var sl = ""
    @State private var mode = "price"
    @State private var slMode = "price"
    @State private var confirm = false
    private var targetTP: Double? {
        ChartProtectionMath.target(entry: state["entry"] as? Double ?? 0, side: state["side"] as? Double ?? 1, value: Double(tp), mode: mode, quantity: abs(state["position"] as? Double ?? 0), multiplier: multiplier, rules: rules)
    }
    private var targetSL: Double? {
        ChartProtectionMath.target(entry: state["entry"] as? Double ?? 0, side: -(state["side"] as? Double ?? 1), value: Double(sl), mode: slMode, quantity: abs(state["position"] as? Double ?? 0), multiplier: multiplier, rules: rules)
    }
    private var valid: Bool {
        (!tpEnabled || targetTP != nil) && (!slEnabled || targetSL != nil)
    }
    var body: some View {
        NavigationStack {
            Form {
                Section("Optional TP / SL · GTC") {
                    Toggle("Enable TP", isOn: $tpEnabled)
                    if tpEnabled {
                        Picker("TP input", selection: $mode) { Text("Target price").tag("price"); Text("Profit").tag("profit"); Text("Profit %").tag("percent") }
                            .onChange(of: mode) { _, value in tp = value == "profit" ? PhoneOrderTemplate.amount : value == "percent" ? "75" : String(state["tp"] as? Double ?? 0) }
                        TextField("TP", text: $tp).keyboardType(.decimalPad)
                        if let targetTP { Text("TP target: " + String(format: "%.4f", targetTP)).font(.caption) }
                    }
                    Toggle("Enable SL", isOn: $slEnabled)
                    if slEnabled {
                        Picker("SL input", selection: $slMode) { Text("Target price").tag("price"); Text("Loss").tag("profit"); Text("Loss %").tag("percent") }
                            .onChange(of: slMode) { _, value in sl = value == "profit" ? PhoneOrderTemplate.amount : value == "percent" ? "10" : String(state["sl"] as? Double ?? 0) }
                        TextField("SL", text: $sl).keyboardType(.decimalPad)
                        if let targetSL { Text("SL target: " + String(format: "%.4f", targetSL)).font(.caption) }
                    }
                    Text("Profit is the total position amount in contract currency before fees: TP gain / SL loss. Targets are rounded to the contract tick.").font(.caption)
                }
                Section {
                    if state["position_only"] as? Bool == true {
                        Text("Add exits to the current position. Profit % uses the broker cost basis, which may include fees.").font(.caption)
                    } else {
                        Text("Existing exits will be canceled before replacement. Protection may be interrupted. A fill or uncertain response stops replacement; inspect the refreshed orders.").font(.caption)
                    }
                    Toggle(isOn: $confirm) {
                        if state["position_only"] as? Bool == true { Text("Confirm adding exits") }
                        else { Text("Confirm replacing protection") }
                    }
                    Button("Apply TP / SL") {
                        var request: [String: Any] = ["action": "set_protection", "expected_ref": state["order_ref"] ?? "", "expected_snapshot": state["edit_snapshot"] ?? [], "confirm_replace_protection": true]
                        if tpEnabled { request["tp"] = targetTP }
                        if slEnabled { request["sl"] = targetSL }
                        apply(request)
                    }.disabled(!valid || !confirm)
                    if state["position_only"] as? Bool != true {
                    Button("Cancel all TP / SL", role: .destructive) {
                        apply(["action": "cancel_protection", "expected_ref": state["order_ref"] ?? "", "confirm_remove_protection": true])
                    }.disabled(!confirm)
                    }
                }
            }.navigationTitle("Position TP / SL").toolbar { Button("Back") { dismiss() } }
        }.onAppear { tp = String(state["tp"] as? Double ?? 0); sl = String(state["sl"] as? Double ?? 0); tpEnabled = (state["tp"] as? Double ?? 0) > 0; slEnabled = (state["sl"] as? Double ?? 0) > 0; if state["position_only"] as? Bool == true { tpEnabled = true; mode = "percent"; tp = "75" } }
    }
}


enum ChartProtectionMath {
    static func breakEven(entry: Double, position: Double, rules: [[String: Any]]) -> Double? {
        guard entry.isFinite, entry > 0, position.isFinite, position != 0,
              let tick = rules.last(where: { ($0["low"] as? Double ?? 0) <= entry })?["increment"] as? Double,
              tick.isFinite, tick > 0 else { return nil }
        let sign = position > 0 ? 1.0 : -1.0
        let units = position > 0 ? ceil(entry / tick - 1e-9) : floor(entry / tick + 1e-9)
        let target = ((units + sign) * tick * 1e9).rounded() / 1e9
        return target.isFinite && target > 0 ? target : nil
    }

    static func multiplier(packet: [String: Any]) -> Double? {
        if packet["multiplier"] == nil, packet["security_type"] as? String == "STK" { return 1 }
        guard let value = packet["multiplier"] as? Double, value.isFinite, value > 0 else { return nil }
        return value
    }
    static func target(entry: Double, side: Double, value: Double?, mode: String, quantity: Double, multiplier: Double, rules: [[String: Any]]) -> Double? {
        if mode != "profit" { return target(entry: entry, side: side, value: value, percent: mode == "percent", rules: rules) }
        guard let value, value.isFinite, value > 0, entry.isFinite, entry > 0, side == -1 || side == 1,
              quantity.isFinite, quantity > 0, multiplier.isFinite, multiplier > 0 else { return nil }
        let raw = entry + side * value / (quantity * multiplier)
        guard raw.isFinite, raw > 0, let tick = rules.last(where: { ($0["low"] as? Double ?? 0) <= raw })?["increment"] as? Double, tick.isFinite, tick > 0 else { return nil }
        let result = (raw / tick).rounded() * tick
        return result.isFinite && result > 0 && side * (result - entry) > 0 ? result : nil
    }
    static func target(entry: Double, side: Double, value: Double?, percent: Bool, rules: [[String: Any]]) -> Double? {
        guard let value, value.isFinite, value > 0 else { return nil }
        if !percent { return value }
        guard entry.isFinite, entry > 0, side == -1 || side == 1 else { return nil }
        let raw = entry * (1 + side * value / 100)
        guard raw.isFinite, raw > 0, let tick = rules.last(where: { ($0["low"] as? Double ?? 0) <= raw })?["increment"] as? Double, tick.isFinite, tick > 0 else { return nil }
        let result = (raw / tick).rounded() * tick
        return result.isFinite && result > 0 ? result : nil
    }
}
