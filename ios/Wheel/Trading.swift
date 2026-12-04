import SwiftUI
import UIKit

struct BackendHTTPError: LocalizedError {
    let status: Int
    let message: String
    var confirmedRejection = false
    var retryAfter: TimeInterval? = nil
    var errorDescription: String? { message }
}

struct PricePickerSnapshot: Identifiable {
    let id = UUID()
    let selected: Double
    let values: [Double]

    init(around value: Double) {
        selected = value
        values = TradeRules.priceChoices(around: value)
    }
}

struct PriceChoiceList: UIViewControllerRepresentable {
    let values: [Double]
    let selected: Double?
    let choose: (Double) -> Void
    func makeUIViewController(context: Context) -> PriceChoiceController {
        PriceChoiceController(values: values, selected: selected, choose: choose)
    }
    func updateUIViewController(_ controller: PriceChoiceController, context: Context) {
        controller.choose = choose
    }
}

final class PriceChoiceController: UITableViewController {
    let values: [Double]
    let selected: Double?
    var choose: (Double) -> Void
    private var positioned = false

    init(values: [Double], selected: Double?, choose: @escaping (Double) -> Void) {
        self.values = values
        self.selected = selected
        self.choose = choose
        super.init(style: .plain)
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func viewDidLoad() {
        super.viewDidLoad()
        tableView.backgroundColor = .clear
        tableView.rowHeight = 52
        tableView.estimatedRowHeight = 0
        tableView.register(UITableViewCell.self, forCellReuseIdentifier: "price")
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        // Position on the first real layout, before presentation, without a delayed jump.
        guard !positioned, tableView.bounds.height > 0,
              let target = TradeRules.priceChoiceID(selected),
              let row = values.firstIndex(where: { TradeRules.priceChoiceID($0) == target }) else { return }
        positioned = true
        tableView.scrollToRow(at: IndexPath(row: row, section: 0), at: .middle, animated: false)
    }

    override func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int { values.count }

    override func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = tableView.dequeueReusableCell(withIdentifier: "price", for: indexPath)
        let value = values[indexPath.row]
        var content = cell.defaultContentConfiguration()
        content.text = money(value)
        content.textProperties.font = .monospacedDigitSystemFont(ofSize: 17, weight: .regular)
        content.textProperties.color = tableView.tintColor
        cell.contentConfiguration = content
        cell.backgroundColor = .clear
        cell.accessoryType = TradeRules.priceChoiceID(value) == TradeRules.priceChoiceID(selected) ? .checkmark : .none
        return cell
    }

    override func tableView(_ tableView: UITableView, didSelectRowAt indexPath: IndexPath) {
        choose(values[indexPath.row])
    }
}

struct PriceInput: View {
    var title: LocalizedStringKey
    @Binding var text: String
    @State private var picker: PricePickerSnapshot?
    var body: some View {
        HStack {
            TextField(title, text: $text).keyboardType(.decimalPad).monospacedDigit()
            Button {
                picker = PricePickerSnapshot(around: TradeRules.price(text) ?? 0.01)
            } label: { Image(systemName: "chevron.up.chevron.down") }
                .buttonStyle(.borderless).accessibilityLabel(title)
        }
        .sheet(item: $picker) { snapshot in
            NavigationStack {
                    PriceChoiceList(values: snapshot.values, selected: snapshot.selected) { value in
                            text = String(format: "%.2f", value)
                            picker = nil
                    }
                    .navigationTitle(title)
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { picker = nil } } }
            }.presentationDetents([.medium, .large])
        }
    }
}

extension Order {
    private enum CodingKeys: String, CodingKey {
        case con_id, chart_con_id, chart_order_ref, chart_remainder_ref, chart_group_id, chart_protection_ref, chart_protection_group_id
        case chart_tif_ref, chart_tif_group_id, client_id
        case gross_pnl, net_pnl, round_trip_commission, contract_multiplier, currency
        case id, ticker, symbol, action, order_type, option_type, strike, expiration, premium, quantity, status
        case tif, option_session, intent, external_ib, ib_status, executed, ib_order_id, perm_id, amendment_pending, error_message, isRollover, filled, avg_fill_price, fill_time, fill_action, commission, commission_currency, realized_pnl
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        // SQLite stores BOOLEAN columns as 0/1; broker-only rows use JSON booleans.
        func flag(_ key: CodingKeys) throws -> Bool? {
            guard values.contains(key) else { return nil }
            if try values.decodeNil(forKey: key) { return nil }
            if let value = try? values.decode(Bool.self, forKey: key) { return value }
            if let value = try? values.decode(Int.self, forKey: key), value == 0 || value == 1 {
                return value == 1
            }
            throw DecodingError.dataCorruptedError(forKey: key, in: values, debugDescription: "Expected boolean or 0/1")
        }
        id = try values.decode(OrderID.self, forKey: .id)
        // Persisted broker IDs are SQLite TEXT; fresh broker responses use numbers.
        func brokerID(_ key: CodingKeys) throws -> Int? {
            guard values.contains(key), try !values.decodeNil(forKey: key) else { return nil }
            if let value = try? values.decode(Int.self, forKey: key) { return value }
            if let text = try? values.decode(String.self, forKey: key), let value = Int(text) { return value }
            throw DecodingError.dataCorruptedError(forKey: key, in: values, debugDescription: "Expected integer broker ID")
        }
        status = try values.decode(String.self, forKey: .status)
        ticker = try values.decodeIfPresent(String.self, forKey: .ticker)
        symbol = try values.decodeIfPresent(String.self, forKey: .symbol)
        action = try values.decodeIfPresent(String.self, forKey: .action)
        option_type = try values.decodeIfPresent(String.self, forKey: .option_type)
        strike = try values.decodeIfPresent(Double.self, forKey: .strike)
        expiration = try values.decodeIfPresent(String.self, forKey: .expiration)
        premium = try values.decodeIfPresent(Double.self, forKey: .premium)
        quantity = try values.decodeIfPresent(Double.self, forKey: .quantity)
        tif = try values.decodeIfPresent(String.self, forKey: .tif)
        option_session = try values.decodeIfPresent(String.self, forKey: .option_session)
        intent = try values.decodeIfPresent(String.self, forKey: .intent)
        con_id = try brokerID(.con_id)
        chart_remainder_ref = try values.decodeIfPresent(String.self, forKey: .chart_remainder_ref)
        chart_con_id = try brokerID(.chart_con_id)
        chart_order_ref = try values.decodeIfPresent(String.self, forKey: .chart_order_ref)
        chart_group_id = try values.decodeIfPresent(String.self, forKey: .chart_group_id)
        chart_protection_ref = try values.decodeIfPresent(String.self, forKey: .chart_protection_ref)
        chart_protection_group_id = try values.decodeIfPresent(String.self, forKey: .chart_protection_group_id)
        chart_tif_ref = try values.decodeIfPresent(String.self, forKey: .chart_tif_ref)
        chart_tif_group_id = try values.decodeIfPresent(String.self, forKey: .chart_tif_group_id)
        client_id = try values.decodeIfPresent(Int.self, forKey: .client_id)
        external_ib = try flag(.external_ib)
        ib_status = try values.decodeIfPresent(String.self, forKey: .ib_status)
        executed = try flag(.executed)
        ib_order_id = try brokerID(.ib_order_id)
        perm_id = try brokerID(.perm_id)
        amendment_pending = try values.decodeIfPresent(String.self, forKey: .amendment_pending)
        error_message = try values.decodeIfPresent(String.self, forKey: .error_message)
        isRollover = try flag(.isRollover)
        filled = try values.decodeIfPresent(Double.self, forKey: .filled)
        gross_pnl = try values.decodeIfPresent(Double.self, forKey: .gross_pnl)
        net_pnl = try values.decodeIfPresent(Double.self, forKey: .net_pnl)
        round_trip_commission = try values.decodeIfPresent(Double.self, forKey: .round_trip_commission)
        order_type = try values.decodeIfPresent(String.self, forKey: .order_type)
        contract_multiplier = (try? values.decode(Double.self, forKey: .contract_multiplier))
            ?? (try? values.decode(String.self, forKey: .contract_multiplier)).flatMap(Double.init)
        currency = try values.decodeIfPresent(String.self, forKey: .currency)
        avg_fill_price = try values.decodeIfPresent(Double.self, forKey: .avg_fill_price)
        fill_time = try values.decodeIfPresent(String.self, forKey: .fill_time)
        fill_action = try values.decodeIfPresent(String.self, forKey: .fill_action)
        commission = try values.decodeIfPresent(Double.self, forKey: .commission)
        commission_currency = try values.decodeIfPresent(String.self, forKey: .commission_currency)
        realized_pnl = try values.decodeIfPresent(Double.self, forKey: .realized_pnl)
    }
}

struct OrderID: Decodable, Hashable, ExpressibleByIntegerLiteral, CustomStringConvertible {
    let description: String
    init(integerLiteral value: Int) { description = String(value) }
    init(_ value: Int) { description = String(value) }
    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let number = try? container.decode(Int.self) { description = String(number) }
        else { description = try container.decode(String.self) }
    }
    var local: Int? { Int(description).flatMap { $0 > 0 ? $0 : nil } }
}

struct ChartJoinGate {
    private(set) var acceptedRevision = 0
    mutating func accept(_ revision: Int) -> Bool {
        guard revision > acceptedRevision else { return false }
        acceptedRevision = revision
        return true
    }
}

enum TradeRules {
    static func flatHistoryRecoveryRequest(state: [String: Any], groupID: String) throws -> [String: Any] {
        let attribution = state["group_attribution"] as? [String: Any]
        let refs = attribution?["recovery_refs"] as? [String]
            ?? (state["group_choices"] as? [[String: Any]] ?? []).compactMap { $0["ref"] as? String }
        let position = (state["account_position"] ?? state["position"]) as? Double
        let mode = state["account_mode"] as? String
        let paper = state["paper"] as? Bool
        let matchedAccount = (mode == "paper" && paper == true) || (mode == "live" && paper == false && state["live_chart_scope"] as? Bool == true)
        let draft = state["flat_draft"] as? [String: String]
        let checkpoint = draft?["checkpoint"]
        if let draft {
            guard let checkpoint, UUID(uuidString: checkpoint) != nil,
                  let target = draft["group_id"], target.isEmpty || target == groupID else {
                throw AppError.message("The recovered draft changed. Refresh the selected order group.")
            }
        }
        guard UUID(uuidString: groupID) != nil, matchedAccount, state["known"] as? Bool == false,
              state["enabled"] as? Bool == true, state["sync_error"] as? Bool != true,
              (state["sync_error"] as? String ?? "").isEmpty || checkpoint != nil,
              let position, position.isFinite, position == 0, !refs.isEmpty,
              refs.allSatisfy({ !$0.isEmpty }), Set(refs).count == refs.count else {
            throw AppError.message("Resolve the current position and orders before starting a new group.")
        }
        var request: [String: Any] = ["action": "reconcile_flat_history", "expected_refs": refs.sorted(), "group_id": groupID]
        request["resume_checkpoint"] = checkpoint
        return request
    }
    static func optionJoinMid(packet: [String: Any], conID: Int, epoch: String?, received: Date?, now: Date = .now) -> Double? {
        guard packet["security_type"] as? String == "OPT", let epoch, !epoch.isEmpty,
              packet["con_id"] as? Int == conID, packet["account_epoch"] as? String == epoch,
              let received, (0..<3).contains(now.timeIntervalSince(received)),
              let server = packet["server_time"] as? Double, server.isFinite,
              let expires = packet["quote_expires_at"] as? Double, expires.isFinite,
              server + now.timeIntervalSince(received) < expires,
              let bid = packet["bid"] as? Double, let ask = packet["ask"] as? Double,
              bid.isFinite, ask.isFinite, bid > 0, ask >= bid else { return nil }
        let rules = (packet["price_rules"] as? [[String: Double]] ?? []).filter {
            ($0["low"]?.isFinite ?? false) && ($0["increment"]?.isFinite ?? false) && ($0["increment"] ?? 0) > 0
        }.sorted { ($0["low"] ?? 0) > ($1["low"] ?? 0) }
        func tick(_ price: Double) -> Double? { rules.first { ($0["low"] ?? 0) <= price }?["increment"] }
        func aligned(_ price: Double) -> Bool { guard let step = tick(price) else { return false }; return abs(price / step - (price / step).rounded()) < 1e-7 }
        let mid = (bid + ask) / 2
        guard aligned(bid), aligned(ask), let step = tick(mid) else { return nil }
        let price = (((mid / step + 1e-9).rounded()) * step * 1e10).rounded() / 1e10
        return price >= bid && price <= ask && aligned(price) ? price : nil
    }

    static func chartQuantityLimit(securityType: String, state: [String: Any]) -> Int {
        state["live_initial_scope"] as? Bool == true ? 1 : securityType == "STK" ? 1000 : 10
    }

    static func liveChartManagementRequest(_ incoming: [String: Any], state: [String: Any], packet: [String: Any], conID: Int, epoch: String?, received: Date?, now: Date = .now) throws -> [String: Any] {
        let useMid = ["OPT", "STK"].contains(packet["security_type"] as? String ?? "")
        guard useMid || state["live_chart_scope"] as? Bool == true || state["live_options_scope"] as? Bool == true || state["live_initial_scope"] as? Bool == true,
              let action = incoming["action"] as? String, ["add", "trim", "close"].contains(action) else { return incoming }
        guard let position = state["position"] as? Double, position.isFinite, position != 0,
              let ref = state["order_ref"] as? String, !ref.isEmpty,
              incoming["expected_ref"] as? String == ref,
              incoming["con_id"] == nil || incoming["con_id"] as? Int == conID,
              incoming["expected_position"] == nil || incoming["expected_position"] as? Double == position else {
            throw AppError.message("Position changed; refresh before managing Live orders.")
        }
        var body = incoming
        body["expected_position"] = position
        let typeField = action == "add" ? "entry_type" : "exit_type"
        let priceField = action == "add" ? "entry" : "exit_price"
        if body[priceField] != nil || body[typeField] != nil {
            let allowed = action == "add" ? ["LMT", "STP"] : ["LMT"]
            guard let selected = body[priceField] as? Double, selected.isFinite, selected > 0, allowed.contains(body[typeField] as? String ?? "") else {
                throw AppError.message("Live order management requires an explicit valid price.")
            }
            return body
        }
        let side = action == "add" ? (position > 0 ? "ask" : "bid") : (position > 0 ? "bid" : "ask")
        guard let epoch, !epoch.isEmpty, packet["account_epoch"] as? String == epoch,
              packet["con_id"] as? Int == conID, let received,
              now.timeIntervalSince(received) >= 0, now.timeIntervalSince(received) < 3,
              let server = packet["server_time"] as? Double, server.isFinite,
              let expires = packet["quote_expires_at"] as? Double, expires.isFinite,
              server + now.timeIntervalSince(received) < expires,
              let bid = packet["bid"] as? Double, let ask = packet["ask"] as? Double,
              bid.isFinite, ask.isFinite, bid > 0, ask >= bid,
              let quote = packet[side] as? Double else {
            throw AppError.message("Wait for a fresh quote for this account and contract.")
        }
        var price = quote
        if useMid {
            let mid = bid + (ask - bid) / 2
            let buy = action == "add" ? position > 0 : position < 0
            let rules = (packet["price_rules"] as? [[String: Double]] ?? []).filter { ($0["low"]?.isFinite ?? false) && ($0["increment"]?.isFinite ?? false) && ($0["increment"] ?? 0) > 0 }.sorted { ($0["low"] ?? 0) > ($1["low"] ?? 0) }
            guard let tick = rules.first(where: { ($0["low"] ?? 0) <= mid })?["increment"] else { throw AppError.message("Waiting for contract price increments.") }
            price = (buy ? floor(mid / tick + 1e-9) : ceil(mid / tick - 1e-9)) * tick
            price = (price * 1e10).rounded() / 1e10
            guard price > 0, let finalTick = rules.first(where: { ($0["low"] ?? 0) <= price })?["increment"], abs(price / finalTick - (price / finalTick).rounded()) < 1e-7 else { throw AppError.message("Midpoint does not match contract price increments.") }
        }
        body[typeField] = "LMT"; body[priceField] = price
        if action == "add" {
            body["side"] = position > 0 ? 1 : -1
            body["expected_tp"] = state["add_tp"] ?? state["tp"]
            body["expected_sl"] = state["sl"]
        }
        return body
    }
    static func chartCloseRequest(_ state: [String: Any]) -> [String: Any] {
        if (state["position"] as? Double ?? 0) == 0, state["entry_editable"] as? Bool == true,
           let ref = state["order_ref"] as? String, let snapshot = state["edit_snapshot"] as? [[String: Any]] {
            return ["action": "edit_entry", "cancel": true, "expected_ref": ref, "expected_snapshot": snapshot]
        }
        var body: [String: Any] = ["action": "close"]
        if let position = state["position"] as? Double { body["expected_position"] = position }
        if let ref = state["order_ref"] as? String { body["expected_ref"] = ref }
        return body
    }

    static func chartTIFs(securityType: String, currency: String, side: Int, entryType: String) -> [String] {
        ["DAY", "GTC"] + (securityType == "STK" && currency == "USD" && [-1, 1].contains(side) && entryType == "LMT" ? ["OVERNIGHT"] : [])
    }

    static func priceChoiceID(_ value: Double?) -> Int? {
        guard let value, value.isFinite, value > 0, value < 1_000_001 else { return nil }
        return Int((value * 100).rounded())
    }
    static func priceChoices(around value: Double?) -> [Double] {
        guard let value, value.isFinite, value > 0, value < 1_000_000 else { return [] }
        let cents = Int((value * 100).rounded())
        return (max(1, cents - 20)...max(1, cents + 20)).map { Double($0) / 100 }
    }
    static func unchanged(_ current: Order, since snapshot: Order) -> Bool {
        current.id == snapshot.id && current.premium == snapshot.premium && current.quantity == snapshot.quantity &&
        current.name == snapshot.name && current.action == snapshot.action && current.intent == snapshot.intent &&
        current.strike == snapshot.strike && current.expiration == snapshot.expiration &&
        current.option_type == snapshot.option_type && current.tif == snapshot.tif
    }
    static func price(_ text: String) -> Double? {
        guard let value = Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")), value > 0,
              text.range(of: #"^\d+(\.\d{1,2})?$"#, options: .regularExpression) != nil else { return nil }
        // NSDecimalNumber.doubleValue can land one float above an entered cent price.
        return Double(text)
    }
    static func editable(_ order: Order) -> Bool {
        order.id.local != nil && order.external_ib != true && order.executed != true && order.status.lowercased() == "pending"
    }
    static func stagedEntryTIFEditable(_ order: Order) -> Bool {
        editable(order) && order.action == "SELL" && (order.intent ?? "OPEN") == "OPEN" &&
        ["CALL", "PUT"].contains(order.option_type ?? "") && order.isRollover != true
    }

    static func amendable(_ order: Order) -> Bool {
        order.id.local != nil && order.external_ib != true && order.executed != true &&
        order.status.lowercased() == "processing" && order.amendment_pending == nil
    }
    static func amendmentQuantityLocked(_ order: Order) -> Bool {
        order.isRollover == true || (order.option_type == "CALL" && order.action == "SELL" && order.intent != "CLOSE")
    }
    static func chartSnapshotMatches(_ order: Order, _ state: [String: Any]) -> Bool {
        guard let id = order.ib_order_id else { return true }
        return (state["edit_snapshot"] as? [[String: Any]])?.contains { $0["order_id"] as? Int == id } == true
    }
    struct EntryChanges {
        let price: Double?
        let quantity: Int?
        let tif: String?

        init(since order: Order, price: Double?, quantity: Int, tif: String) {
            let displayed = order.premium.flatMap { Double(String(format: "%.2f", $0)) }
            self.price = price == displayed ? nil : price
            self.quantity = Double(quantity) == order.quantity ? nil : quantity
            self.tif = tif == order.tif ? nil : tif
        }
        var isEmpty: Bool { price == nil && quantity == nil && tif == nil }
    }
    static func chartEditRequest(_ order: Order, state: [String: Any], price: Double?, quantity: Int, tif: String, confirmRemoveProtection: Bool) -> [String: Any]? {
        guard chartManageable(order), chartSnapshotMatches(order, state), (order.filled ?? 0) == 0,
              let ref = order.chart_order_ref, state["order_ref"] as? String == ref,
              state["entry_editable"] as? Bool == true,
              let snapshot = state["edit_snapshot"] as? [[String: Any]], !snapshot.isEmpty,
              let originalPrice = order.premium, let originalQuantity = order.quantity, let originalTIF = order.tif,
              let brokerPrice = state["entry"] as? Double,
              let brokerQuantity = state["quantity"] as? Double ?? (state["orders"] as? [[String: Any]])?.filter({ ($0["role"] as? String ?? "").hasPrefix("entry") }).reduce(0, { $0 + ($1["quantity"] as? Double ?? 0) }),
              let brokerTIF = state["tif"] as? String,
              let price, price.isFinite, price > 0,
              (1...(order.option_type == "STOCK" ? 1000 : 10)).contains(quantity),
              (state["allowed_tifs"] as? [String] ?? ["DAY", "GTC"]).contains(tif),
              tif != "OVERNIGHT" || state["mode"] as? String == "overnight_entry" || confirmRemoveProtection else { return nil }
        // Untouched fields follow the broker snapshot, including edits made on another device.
        var body: [String: Any] = ["action": "edit_entry", "expected_ref": ref, "expected_snapshot": snapshot,
                                   "confirm_remove_protection": confirmRemoveProtection]
        let changes = EntryChanges(since: order, price: price, quantity: quantity, tif: tif)
        if let price = changes.price {
            guard brokerPrice == originalPrice else { return nil }
            body["price"] = NSDecimalNumber(string: String(price), locale: Locale(identifier: "en_US_POSIX"))
        }
        if let quantity = changes.quantity {
            guard brokerQuantity == originalQuantity else { return nil }
            body["quantity"] = quantity
        }
        if let tif = changes.tif {
            guard brokerTIF == originalTIF else { return nil }
            body["tif"] = tif
        }
        return body
    }
    static func chartManageable(_ order: Order) -> Bool {
        order.chart_con_id != nil && order.chart_order_ref?.hasPrefix("WheelPaper:") == true &&
        order.executed != true && ["submitted", "presubmitted"].contains(order.status.lowercased())
    }
    static func remainderCancelable(_ order: Order) -> Bool {
        guard let filled = order.filled, let total = order.quantity else { return false }
        return ["CALL", "PUT"].contains(order.option_type ?? "") && order.chart_remainder_ref?.hasPrefix("WheelPaper:") == true &&
            order.con_id != nil && order.ib_order_id != nil && order.client_id != nil && (order.perm_id ?? 0) > 0 &&
            order.executed != true && ["submitted", "presubmitted"].contains(order.status.lowercased()) && filled > 0 && filled < total
    }
    static func protectionCancelable(_ order: Order) -> Bool {
        order.con_id != nil && order.chart_protection_ref?.hasPrefix("WheelPaper:") == true &&
        order.executed != true && ["submitted", "presubmitted"].contains(order.status.lowercased())
    }
    static func exitTIFEditable(_ order: Order) -> Bool {
        order.con_id != nil && order.chart_tif_ref?.hasPrefix("WheelPaper:") == true &&
        order.perm_id != nil && order.client_id != nil && order.ib_order_id != nil &&
        order.executed != true && ["DAY", "GTC"].contains(order.tif ?? "") &&
        ["submitted", "presubmitted"].contains(order.status.lowercased())
    }
    static func cancelable(_ order: Order) -> Bool {
        if protectionCancelable(order) || remainderCancelable(order) { return true }
        if chartManageable(order) { return true }
        return order.id.local != nil && order.external_ib != true && ["pending", "processing", "submitted", "presubmitted"].contains(order.status.lowercased())
    }
    static func hasUnsavedEdits(_ order: Order, price: String, quantity: Int) -> Bool {
        TradeRules.price(price) != order.premium || (order.intent != "CLOSE" && Double(quantity) != order.quantity)
    }
}

// Writes use a redirect-free session and are never automatically retried.
final class NoRedirect: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

@MainActor @Observable
final class TradingSession {
    var busy = false
    var version = 0
    var message: String?
    private var acknowledgedMessage = false
    func ordersDidRefresh() {
        guard acknowledgedMessage, !uncertain, !busy else { return }
        message = nil
        acknowledgedMessage = false
    }
    var uncertain = UserDefaults.standard.bool(forKey: "unresolvedTradingWrite")
    var accountMode: String?
    private var paperRequests: [String: String]
    private func paperKey(_ base: String, _ cid: Int, groupID: String) -> String? {
        guard let accountMode, ["paper", "live"].contains(accountMode) else { return nil }
        let address = base.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        return accountMode + "|" + address + "|" + String(cid) + (groupID.isEmpty ? "" : "|" + groupID)
    }
    private func pendingKey(base: String, conID: Int, groupID: String) -> String? {
        guard let key = paperKey(base, conID, groupID: groupID) else { return nil }
        if paperRequests[key] != nil { return key }
        return paperRequests.keys.first { $0.hasPrefix(key + "|legacy:") }
    }
    func paperPending(base: String, conID: Int, groupID: String = "") -> Bool {
        pendingKey(base: base, conID: conID, groupID: groupID) != nil
    }
    private func savePaperRequests() { UserDefaults.standard.set(paperRequests, forKey: "pendingPaperChartRequests") }
    @discardableResult
    func reconcilePaper(base: String, conID: Int, groupID: String = "") async -> String? {
        let epoch = accountEpoch
        guard !busy, let mode = accountMode, let key = pendingKey(base: base, conID: conID, groupID: groupID), let id = paperRequests[key] else { return nil }
        if let result = try? await get("api/portfolio/paper-chart/\(conID)", base: base, query: [URLQueryItem(name: "request_id", value: id), URLQueryItem(name: "account_mode", value: mode)] + (groupID.isEmpty ? [] : [URLQueryItem(name: "group_id", value: groupID)])),
           accountEpoch == epoch, accountMode == mode, result["account_mode"] as? String == mode,
           result["confirmed"] as? Bool == true, paperRequests[key] == id {
            paperRequests.removeValue(forKey: key); savePaperRequests()
            return result["message"] as? String
        }
        return nil
    }
    var demoOrders = [Order(id: 1, ticker: "TSLL", action: "BUY", option_type: "PUT", strike: 9, expiration: "20261016", premium: 0.01, quantity: 1, status: "pending", tif: "GTC", intent: "CLOSE")]
    private let metadataCache = ContractMetadataCache()
    private let session: URLSession
    init(session: URLSession? = nil) {
        let defaults = UserDefaults.standard
        let saved = defaults.dictionary(forKey: "pendingPaperChartRequests") as? [String: String] ?? [:]
        var scoped = saved
        // Older versions did not record the profile. Keep its claim in both journals
        // until each profile has independently confirmed that request.
        for (key, id) in saved where !key.hasPrefix("paper|") && !key.hasPrefix("live|") {
            for mode in ["paper", "live"] {
                let claim = mode + "|" + key
                if scoped[claim] != id { scoped[claim + "|legacy:" + id] = id }
            }
            scoped.removeValue(forKey: key)
        }
        paperRequests = scoped
        if scoped != saved { defaults.set(scoped, forKey: "pendingPaperChartRequests") }
        self.session = session ?? URLSession(configuration: .ephemeral, delegate: NoRedirect(), delegateQueue: nil)
    }
    var chartReplacementRefs: [String: String] = [:]
    func currentChartOrder(_ initial: Order, orders: [Order]) -> Order? {
        if let exact = orders.first(where: { $0.id == initial.id }) { return exact }
        guard var ref = initial.chart_order_ref, let cid = initial.chart_con_id else { return nil }
        var seen = Set<String>()
        while let next = chartReplacementRefs[ref], seen.insert(ref).inserted { ref = next }
        guard ref != initial.chart_order_ref else { return nil }
        let matches = orders.filter { $0.chart_order_ref == ref && $0.chart_con_id == cid }
        return matches.count == 1 ? matches[0] : nil
    }
    var accountEpoch: String?
    private var nextDemoID = 2
    func resetContext() { message = nil; acknowledgedMessage = false; metadataCache.clear(); chartReplacementRefs = [:] }
    func acknowledgeReview() {
        uncertain = false
        UserDefaults.standard.set(false, forKey: "unresolvedTradingWrite")
        message = nil
    }

    func get(_ path: String, base: String, query: [URLQueryItem] = []) async throws -> [String: Any] {
        var components = URLComponents(url: try endpoint(base, path), resolvingAgainstBaseURL: false)!
        components.queryItems = query.isEmpty ? nil : query
        var request = URLRequest(url: components.url!, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30)
        request.httpMethod = "GET"
        let metadataRequest = request
        return try await metadataCache.load(components.url!) { [self] in
            try await send(metadataRequest)
        }
    }

    // Only the read before selection may retry. Never replay the selection POST.
    private func profilesBeforeSelection(base: String) async throws -> [String: Any] {
        var retries = 2
        while true {
            try Task.checkCancellation()
            do {
                return try await get("api/account/profiles", base: base)
            } catch {
                let temporaryHTTP = (error as? BackendHTTPError).map { [502, 503, 504].contains($0.status) } ?? false
                guard retries > 0, temporaryHTTP else { throw error }
                retries -= 1
                try await Task.sleep(for: .seconds(2))
            }
        }
    }

    func selectAccount(base: String, mode: String) async throws -> [String: Any] {
        guard !busy else { throw AppError.message("Wait for the current request before switching accounts.") }
        busy = true; version += 1
        defer { busy = false }
        let state = try await profilesBeforeSelection(base: base)
        try Task.checkCancellation()
        accountMode = state["selected"] as? String
        accountEpoch = state["epoch"] as? String
        var request = URLRequest(url: try endpoint(base, "api/account/select"), timeoutInterval: 35)
        request.httpMethod = "POST"
        request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["mode": mode])
        let result = try await send(request)
        accountMode = result["selected"] as? String
        accountEpoch = result["epoch"] as? String
        return result
    }

    func paperChartWrite(base: String, conID: Int, body: [String: Any], expectedEpoch: String? = nil) async throws -> [String: Any] {
        let groupID = body["group_id"] as? String ?? ""
        guard let key = paperKey(base, conID, groupID: groupID) else { throw AppError.message("Account changed; refresh before editing.") }
        let epoch = accountEpoch
        await reconcilePaper(base: base, conID: conID, groupID: groupID)
        guard key == paperKey(base, conID, groupID: groupID), epoch == accountEpoch, expectedEpoch == nil || expectedEpoch == accountEpoch else { throw AppError.message("Account changed; refresh before editing.") }
        guard !busy, !paperPending(base: base, conID: conID, groupID: groupID) else { throw AppError.message("This order is awaiting broker confirmation. Other charts remain available.") }
        var components = URLComponents(url: try endpoint(base, "api/portfolio/paper-chart/\(conID)"), resolvingAgainstBaseURL: false)!
        if !groupID.isEmpty { components.queryItems = [URLQueryItem(name: "group_id", value: groupID)] }
        var request = URLRequest(url: components.url!, timeoutInterval: 35)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
        let id = UUID().uuidString
        var payload = body; payload["request_id"] = id
        if groupID.isEmpty { payload.removeValue(forKey: "group_id") }
        request.httpBody = try JSONSerialization.data(withJSONObject: payload)
        busy = true; version += 1
        defer { busy = false }
        paperRequests[key] = id; savePaperRequests()
        let result: [String: Any]
        do { result = try await send(request) }
        catch let error as BackendHTTPError where error.confirmedRejection {
            paperRequests.removeValue(forKey: key); savePaperRequests()
            throw error
        }
        if ["acknowledged", "rejected", "working", "filled", "canceled", "pending"].contains(result["status"] as? String ?? "") {
            paperRequests.removeValue(forKey: key); savePaperRequests()
        }
        return result
    }

    func manageChartEntry(_ order: Order, operation: String, price: Double? = nil, quantity: Int? = nil, tif: String? = nil, confirmRemoveProtection: Bool = false, store: WheelStore) async -> Bool {
        let remainder = operation == "cancel" && TradeRules.remainderCancelable(order)
        if operation == "cancel", ["CALL", "PUT"].contains(order.option_type ?? ""), (order.filled ?? 0) > 0, !remainder {
            message = "Order changed; refresh before canceling"; return false
        }
        guard !store.demo, store.chartTradingAvailable, remainder || TradeRules.chartManageable(order),
              let cid = remainder ? order.con_id : order.chart_con_id,
              let ref = remainder ? order.chart_remainder_ref : order.chart_order_ref, let epoch = accountEpoch else { return false }
        let base = store.address, groupID = order.chart_group_id ?? ""
        let query = groupID.isEmpty ? [] : [URLQueryItem(name: "group_id", value: groupID)]
        var body: [String: Any] = ["action": "manage_entry", "operation": operation, "expected_ref": ref]
        if let price { body["price"] = price; body["expected_price"] = order.premium }
        do {
            if operation == "cancel" {
                let state = try await get("api/portfolio/paper-chart/\(cid)", base: base, query: query)
                guard state["order_ref"] as? String == ref else { message = "Order changed; refresh before canceling"; return false }
                if remainder {
                    guard let target = state["partial_entry_cancel"] as? [String: Int],
                          target["order_id"] == order.ib_order_id, target["perm_id"] == order.perm_id,
                          target["client_id"] == order.client_id, let snapshot = state["edit_snapshot"] as? [[String: Any]],
                          snapshot.count == 1, snapshot[0]["order_id"] as? Int == order.ib_order_id,
                          snapshot[0]["quantity"] as? Double == order.quantity, snapshot[0]["filled"] as? Double == order.filled else {
                        message = "Order changed; refresh before canceling"; return false
                    }
                    body = ["action": "edit_entry", "cancel": true, "expected_ref": ref, "expected_snapshot": snapshot, "partial_entry_cancel": target]
                } else if state["entry_editable"] as? Bool == true, let snapshot = state["edit_snapshot"] as? [[String: Any]] {
                    guard TradeRules.chartSnapshotMatches(order, state) else { message = "Order changed; refresh before canceling"; return false }
                    body = ["action": "edit_entry", "cancel": true, "expected_ref": ref, "expected_snapshot": snapshot]
                } else if state["mode"] as? String != "overnight_entry" { message = "Order changed; refresh before canceling"; return false }
            } else if operation == "amend", let quantity, let tif {
                let state = try await get("api/portfolio/paper-chart/\(cid)", base: base, query: query)
                guard let request = TradeRules.chartEditRequest(order, state: state, price: price, quantity: quantity, tif: tif, confirmRemoveProtection: confirmRemoveProtection) else { message = "Order changed or settings unavailable. Reopen the order to review its terms."; return false }
                guard request["price"] != nil || request["quantity"] != nil || request["tif"] != nil else { message = "No changes to save."; return true }
                body = request
            }
            guard store.address == base, accountEpoch == epoch, store.chartTradingAvailable, !store.demo else { return false }
            if !groupID.isEmpty { body["group_id"] = groupID }
            let result = try await paperChartWrite(base: base, conID: cid, body: body, expectedEpoch: epoch)
            message = result["message"] as? String
            if result["success"] as? Bool == true,
               let state = result["state"] as? [String: Any], let replacement = state["order_ref"] as? String, replacement != ref {
                chartReplacementRefs[ref] = replacement
            }
            return result["success"] as? Bool == true || result["status"] as? String == "canceled"
        } catch { message = error.localizedDescription; return false }
    }
    func amendExitTIF(_ order: Order, tif: String, store: WheelStore) async -> Bool {
        guard !store.demo, store.chartTradingAvailable, TradeRules.exitTIFEditable(order),
              ["DAY", "GTC"].contains(tif), let cid = order.con_id,
              let ref = order.chart_tif_ref, let oid = order.ib_order_id,
              let perm = order.perm_id, let client = order.client_id,
              let quantity = order.quantity, let price = order.premium, let currentTIF = order.tif,
              let epoch = accountEpoch, !uncertain, !busy, tif != currentTIF else {
            message = "Order or connection changed. Refresh before editing."
            return false
        }
        let base = store.address
        let groupID = order.chart_tif_group_id ?? ""
        if paperPending(base: base, conID: cid, groupID: groupID) {
            let outcome = await reconcilePaper(base: base, conID: cid, groupID: groupID)
            guard accountEpoch == epoch, store.address == base else { return false }
            message = outcome ?? "Check the broker status before submitting another change."
            await store.refreshOrders(afterWrite: true)
            return false
        }
        let body: [String: Any] = ["action": "amend_exit_tif", "expected_ref": ref,
            "order_id": oid, "perm_id": perm, "client_id": client, "tif": tif,
            "group_id": groupID,
            "expected": ["quantity": quantity, "price": price, "tif": currentTIF]]
        do {
            let result = try await paperChartWrite(base: base, conID: cid, body: body, expectedEpoch: epoch)
            guard accountEpoch == epoch, store.address == base else { return false }
            message = result["message"] as? String ?? "Check the broker status before submitting another change."
            await store.refreshOrders(afterWrite: true)
            return result["success"] as? Bool == true
        } catch { message = error.localizedDescription; return false }
    }
    func cancelFromOrders(_ order: Order, store: WheelStore) async -> Bool {
        guard TradeRules.cancelable(order) else { return false }
        if TradeRules.protectionCancelable(order), let cid = order.con_id, let ref = order.chart_protection_ref {
            guard !store.demo, store.chartTradingAvailable else { return false }
            do {
                let result = try await paperChartWrite(base: store.address, conID: cid, body: ["action": "cancel_protection", "expected_ref": ref, "confirm_remove_protection": true, "group_id": order.chart_protection_group_id ?? ""])
                message = result["message"] as? String ?? "Check broker protection status."
                await store.refreshOrders()
                return result["success"] as? Bool == true
            } catch { message = error.localizedDescription; return false }
        }
        if TradeRules.remainderCancelable(order) || TradeRules.chartManageable(order) { return await manageChartEntry(order, operation: "cancel", store: store) }
        guard let id = order.id.local else { return false }
        return await write("api/options/cancel/\(id)", store: store)
    }

    func chartStream(base: String, conID: Int, interval: Int, marketSession: String,
                     receive: @escaping ([String: Any]) -> Void) async throws {
        var url = URLComponents(url: try endpoint(base, "api/portfolio/stock-chart-stream/\(conID)"), resolvingAgainstBaseURL: false)!
        url.queryItems = [URLQueryItem(name: "interval", value: String(interval)), URLQueryItem(name: "session", value: marketSession)]
        var request = URLRequest(url: url.url!, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        let (bytes, response) = try await session.bytes(for: request)
        defer { bytes.task.cancel() }
        guard let http = response as? HTTPURLResponse, http.statusCode == 200,
              http.value(forHTTPHeaderField: "Content-Type")?.contains("text/event-stream") == true else {
            var body = Data()
            for try await byte in bytes {
                body.append(byte)
                if body.count >= 8192 { break }
            }
            let details = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any]
            throw AppError.message(details?["error"] as? String ?? "Chart stream unavailable")
        }
        var lastPacket = Date()
        let watchdog = Task { @MainActor in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
                if Date().timeIntervalSince(lastPacket) > 8 { bytes.task.cancel(); return }
            }
        }
        defer { watchdog.cancel() }
        var sequence = 0
        var bars: [Int: [String: Any]] = [:]
        var orderedTimes: [Int] = []
        var generation: String?
        let streamID = UUID().uuidString
        try await withTaskCancellationHandler {
            for try await line in bytes.lines {
                try Task.checkCancellation()
                guard line.hasPrefix("data: "), let data = line.dropFirst(6).data(using: .utf8),
                      var packet = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let next = packet["sequence"] as? Int,
                      packet["con_id"] as? Int == conID,
                      let updates = packet["bars"] as? [[String: Any]] else { continue }
                if packet["mode"] as? String == "snapshot" {
                    bars = [:]; orderedTimes = []; generation = packet["generation"] as? String
                } else if sequence == 0 || next != sequence + 1 || generation != packet["generation"] as? String {
                    throw AppError.message("Chart stream resynchronizing")
                }
                sequence = next
                lastPacket = Date()
                var reorder = false
                for bar in updates {
                    if let stamp = bar["time"] as? Int {
                        if bars[stamp] == nil {
                            if let last = orderedTimes.last, stamp < last { reorder = true }
                            orderedTimes.append(stamp)
                        }
                        bars[stamp] = bar
                    }
                }
                if reorder { orderedTimes.sort() }
                packet["stream_id"] = streamID
                packet["changed_bars"] = updates
                packet["bars"] = orderedTimes.compactMap { bars[$0] }
                receive(packet)
            }
        } onCancel: {
            // Interrupt a suspended read immediately instead of waiting for the next byte.
            bytes.task.cancel()
        }
        try Task.checkCancellation()
        throw AppError.message("Chart stream reconnecting")
    }

    func synchronizedOrders(base: String) async throws -> Orders {
        // This endpoint reconciles status only; it does not submit or cancel orders.
        var request = URLRequest(url: try endpoint(base, "api/options/check-orders"), timeoutInterval: 30)
        request.httpMethod = "POST"
        request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["force_discovery": false])
        let payload = try await send(request)
        guard payload["success"] as? Bool == true else { throw AppError.message("Order status could not be verified.") }
        return try JSONDecoder().decode(Orders.self, from: JSONSerialization.data(withJSONObject: payload))
    }

    private func endpoint(_ base: String, _ path: String) throws -> URL {
        guard let url = URL(string: base.trimmingCharacters(in: .whitespacesAndNewlines)), url.scheme == "https", url.host != nil, url.user == nil, url.password == nil, url.query == nil, url.fragment == nil else { throw AppError.message("A private HTTPS backend address is required.") }
        return url.appendingPathComponent(path)
    }

    private func send(_ request: URLRequest) async throws -> [String: Any] {
        var request = request
        if let accountEpoch { request.setValue(accountEpoch, forHTTPHeaderField: "X-Wheel-Account-Epoch") }
        let reference = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        request.setValue(reference, forHTTPHeaderField: "X-Wheel-Request-ID")
        let operation = request.url?.lastPathComponent ?? "request"
        let diagnostic = "\(request.httpMethod ?? "GET") \(operation) · ref \(reference)"
        let data: Data
        let response: URLResponse
        do { (data, response) = try await session.data(for: request) }
        catch {
            if Task.isCancelled { throw error }
            throw AppError.message("\(connectionMessage(error)) [\(diagnostic)]")
        }
        guard let http = response as? HTTPURLResponse else { throw AppError.message("Invalid backend response.") }
        let payload = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        guard (200..<300).contains(http.statusCode), let payload else {
            let source = http.value(forHTTPHeaderField: "X-Wheel-Response-Origin") == "application" ? "application" : "unverified origin"
            if request.httpMethod != "GET", source == "application", [400, 403, 409, 422].contains(http.statusCode) {
                ChartTradeSounds.shared.play("rejected", enabled: ChartTradeSounds.shared.enabled)
            }
            let retryAfter = http.value(forHTTPHeaderField: "Retry-After").flatMap(Double.init)
            throw BackendHTTPError(status: http.statusCode, message: "\(payload?["error"] as? String ?? "Request failed.") [HTTP \(http.statusCode) · \(source) · \(diagnostic)]", confirmedRejection: source == "application" && [400, 403, 409, 422].contains(http.statusCode), retryAfter: retryAfter.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil })
        }
        if request.httpMethod != "GET", payload["status"] as? String == "rejected" {
            ChartTradeSounds.shared.play("rejected", enabled: ChartTradeSounds.shared.enabled)
        }
        if let error = payload["error"] as? String { throw AppError.message("\(error) [\(diagnostic)]") }
        return payload
    }

    func executeWithPrice(_ order: Order, price: String, store: WheelStore) async -> Bool {
        guard TradeRules.editable(order), let id = order.id.local, let limit = TradeRules.price(price),
              let current = store.orders.first(where: { $0.id == order.id }),
              TradeRules.editable(current), TradeRules.unchanged(current, since: order) else { return false }
        let address = store.address
        let demo = store.demo
        let epoch = accountEpoch
        if limit != order.premium {
            guard await write("api/options/order/\(id)/premium", method: "PUT", body: ["premium": limit], store: store) else { return false }
        }
        guard address == store.address, demo == store.demo, epoch == accountEpoch else { return false }
        return await executeStaged(order, store: store)
    }

    func executeStaged(_ order: Order, store: WheelStore) async -> Bool {
        guard TradeRules.editable(order), let id = order.id.local else { return false }
        var body = TradeRules.stagedEntryTIFEditable(order) ? ["expected_tif": order.tif ?? "DAY"] : [:]
        if order.option_session == "EXTENDED" { body["expected_option_session"] = "EXTENDED" }
        return await write("api/options/execute/\(id)", body: body, store: store)
    }

    func saveStagedEntryTIF(_ order: Order, tif: String, store: WheelStore) async -> Bool {
        guard TradeRules.stagedEntryTIFEditable(order), let id = order.id.local,
              ["DAY", "GTC"].contains(tif) else { return false }
        return await write("api/options/order/\(id)/tif", method: "PUT",
                           body: ["expected_tif": order.tif ?? "DAY", "tif": tif], store: store)
    }

    func write(_ path: String, method: String = "POST", body: [String: Any] = [:], store: WheelStore) async -> Bool {
        guard !busy, store.demo || !uncertain else { return false }
        busy = true
        version += 1
        message = nil
        acknowledgedMessage = false
        let canceledOrder = path.hasPrefix("api/options/cancel/")
            ? store.orders.first { $0.id.local == Int(path.split(separator: "/").last ?? "") } : nil
        defer { busy = false; version += 1 }
        do {
            if store.demo {
                if path == "api/options/rollover" {
                    guard let id = body["current_con_id"] as? Int, let position = store.portfolio?.positions.first(where: { $0.con_id == id }), position.position < 0 else { throw AppError.message("Short position not found.") }
                    let qty = Double(body["quantity"] as? Int ?? 1)
                    demoOrders.append(Order(id: OrderID(nextDemoID), ticker: position.symbol, action: "BUY", option_type: position.option_type, strike: position.strike, expiration: position.expiration, premium: body["current_limit_price"] as? Double, quantity: qty, status: "pending", tif: "GTC", intent: "CLOSE", isRollover: true))
                    nextDemoID += 1
                    demoOrders.append(Order(id: OrderID(nextDemoID), ticker: position.symbol, action: "SELL", option_type: position.option_type, strike: body["new_strike"] as? Double, expiration: body["new_expiration"] as? String, premium: body["new_limit_price"] as? Double, quantity: qty, status: "pending", tif: "DAY", intent: "OPEN", isRollover: true))
                    nextDemoID += 1
                } else if path.hasSuffix("close-order") {
                    guard let id = body["con_id"] as? Int,
                          let position = store.portfolio?.positions.first(where: { $0.con_id == id }),
                          let qty = body["quantity"] as? Int, qty > 0, Double(qty) <= abs(position.position) else {
                        throw AppError.message("Position quote is invalid. Refresh before staging.")
                    }
                    demoOrders.append(Order(id: OrderID(nextDemoID), ticker: position.symbol,
                        action: position.position < 0 ? "BUY" : "SELL", option_type: position.security_type == "STK" ? "STOCK" : position.option_type,
                        strike: position.strike, expiration: position.expiration, premium: body["limit_price"] as? Double,
                        quantity: Double(qty), status: "pending", tif: position.security_type == "STK" ? (body["tif"] as? String ?? "GTC") : "GTC", intent: "CLOSE"))
                    nextDemoID += 1
                } else { try simulate(path, body: body) }
                store.orders = demoOrders
                if var canceledOrder {
                    canceledOrder.status = "cancelled"
                    canceledOrder.ib_status = nil
                    store.retainCompleted([canceledOrder])
                    store.opportunities.confirmCancellation(canceledOrder, remaining: store.orders)
                }
                message = "Demo updated. No broker request was sent."
                acknowledgedMessage = true
                return true
            }
            var request = URLRequest(url: try endpoint(store.address, path), timeoutInterval: 30)
            request.httpMethod = method
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue("1", forHTTPHeaderField: "X-All-You-Need-Is-Wheel")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
            if method == "PUT", path.hasSuffix("/tif") {
                // This edit only changes the local draft. Execute checks the saved TIF again.
                let epoch = accountEpoch, address = store.address
                let result = try await send(request)
                guard epoch == accountEpoch, address == store.address, !store.demo else { return false }
                guard result["success"] as? Bool == true, let saved = result["tif"] as? String,
                      saved == body["tif"] as? String else { throw AppError.message("Refresh Orders to verify the draft time in force.") }
                if let id = Int(path.split(separator: "/").dropLast().last ?? ""),
                   let index = store.orders.firstIndex(where: { $0.id.local == id && TradeRules.stagedEntryTIFEditable($0) }) {
                    store.orders[index].tif = saved
                }
                message = "Draft time in force saved."
                acknowledgedMessage = true
                return true
            }
            // Persist before dispatch, including app termination while awaiting an acknowledgement.
            uncertain = true
            UserDefaults.standard.set(true, forKey: "unresolvedTradingWrite")
            let result = try await send(request)
            guard result["success"] as? Bool == true, result["status"] as? String != "unknown" else {
                throw AppError.message(result["message"] as? String ?? "Order outcome needs verification in IB and the web app.")
            }
            uncertain = false
            UserDefaults.standard.set(false, forKey: "unresolvedTradingWrite")
            message = result["message"] as? String ?? "Request acknowledged. Refresh Orders to check broker status."
            acknowledgedMessage = true
            // Apply the acknowledgement before polling, so a failed refresh cannot
            // leave a submitted order executable as a local pending draft.
            if path.hasPrefix("api/options/execute/"),
               let id = Int(path.split(separator: "/").last ?? ""),
               let index = store.orders.firstIndex(where: { $0.id.local == id }) {
                let status = result["status"] as? String ?? "unknown"
                store.orders[index].status = ["processing", "executed"].contains(status) ? status : "unknown"
                let details = result["execution_details"] as? [String: Any]
                store.orders[index].ib_status = details?["ib_status"] as? String
                store.orders[index].executed = status == "executed"
            }
            if let canceledOrder, ["canceled", "cancelled"].contains((result["status"] as? String ?? "").lowercased()) {
                var confirmed = canceledOrder
                confirmed.status = "cancelled"
                confirmed.ib_status = result["ib_status"] as? String
                let details = result["execution_details"] as? [String: Any]
                if let filled = details?["filled"] as? Double, filled.isFinite, filled >= (confirmed.filled ?? 0) {
                    confirmed.filled = filled
                    confirmed.avg_fill_price = details?["avg_fill_price"] as? Double ?? confirmed.avg_fill_price
                }
                confirmed.amendment_pending = nil
                store.retainCompleted([confirmed])
                store.opportunities.confirmCancellation(canceledOrder, remaining: store.orders)
                store.orders.removeAll { $0.id == canceledOrder.id }
            }
            return true
        } catch {
            if (error as? BackendHTTPError)?.confirmedRejection == true {
                uncertain = false
                UserDefaults.standard.set(false, forKey: "unresolvedTradingWrite")
            }
            message = error.localizedDescription + (uncertain && !store.demo ? " Do not resubmit. Verify in IB and the web app; trading is locked pending review." : "")
            return false
        }
    }

    private func simulate(_ path: String, body: [String: Any]) throws {
        if path.hasSuffix("close-order") || path == "api/options/order" {
            let close = path.hasSuffix("close-order")
            let order = Order(id: OrderID(nextDemoID), ticker: body["ticker"] as? String ?? "TSLL", action: close ? "BUY" : "SELL", option_type: body["option_type"] as? String ?? "PUT", strike: body["strike"] as? Double ?? 9, expiration: body["expiration"] as? String ?? "20261016", premium: body[close ? "limit_price" : "premium"] as? Double, quantity: Double(body["quantity"] as? Int ?? 1), status: "pending", tif: close ? "GTC" : (body["tif"] as? String ?? "DAY"), intent: close ? "CLOSE" : "OPEN")
            demoOrders.append(order); nextDemoID += 1
        } else {
            let parts = path.split(separator: "/")
            guard let id = parts.compactMap({ Int($0) }).first, let index = demoOrders.firstIndex(where: { $0.id.local == id }) else { throw AppError.message("Order no longer exists.") }
            if let expected = body["expected_tif"] as? String, expected != (demoOrders[index].tif ?? "DAY") {
                throw AppError.message("Draft time in force changed. Refresh Orders.")
            }
            if path.contains("execute") { demoOrders[index].status = "processing" }
            else if path.hasSuffix("/tif") {
                guard TradeRules.stagedEntryTIFEditable(demoOrders[index]), let tif = body["tif"] as? String,
                      ["DAY", "GTC"].contains(tif) else { throw AppError.message("Draft is no longer editable.") }
                demoOrders[index].tif = tif
            }
            else if path.contains("cancel") { demoOrders.remove(at: index) }
            else if path.hasSuffix("amend") {
                guard TradeRules.amendable(demoOrders[index]),
                      let qty = body["quantity"] as? Int, Double(qty) > (demoOrders[index].filled ?? 0),
                      !TradeRules.amendmentQuantityLocked(demoOrders[index]) || Double(qty) == demoOrders[index].quantity else { throw AppError.message("Order is not ready for modification; verify its broker state") }
                demoOrders[index].quantity = Double(qty)
                demoOrders[index].premium = body["premium"] as? Double
                demoOrders[index].tif = body["tif"] as? String
            }
            else if path.hasSuffix("premium") { demoOrders[index].premium = body["premium"] as? Double }
            else if path.hasSuffix("quantity") { demoOrders[index].quantity = (body["quantity"] as? Int).map(Double.init) }
        }
    }
}

struct TradingNotice: View {
    @Environment(WheelStore.self) private var store
    var body: some View {
        if !store.demo && store.trading.uncertain {
            Label("Unconfirmed request. Check IB and the web app before further trading.", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
        }
        if let message = store.trading.message { NoticeText(message).font(.footnote).foregroundStyle(.secondary) }
        if store.trading.busy { ProgressView("Sending request…") }
    }
}

struct OrderDetail: View {
    @Environment(\.locale) private var locale
    private var localizedAction: String { localizedLabel(action ?? "Confirm", locale: locale) }
    let initial: Order
    @Environment(WheelStore.self) private var store
    @State private var price = ""
    @State private var action: String?
    @State private var quantity = 1
    @State private var timing = "DAY"
    @State private var savingExitTIF = false
    @State private var confirmChartOVT = false
    @State private var editingSnapshot: Order?
    @State private var pricePicker: PricePickerSnapshot?
    @AppStorage("confirmBeforeOrderExecution") private var confirmExecution = true
    @State private var sourceContext: String?
    private var context: String { "\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")" }
    private var completed: Order? { sourceContext == context ? store.completedOrders[initial.id] : nil }
    private var chartEntryChanges: TradeRules.EntryChanges? {
        guard let editingSnapshot, TradeRules.chartManageable(editingSnapshot) else { return nil }
        return .init(since: editingSnapshot, price: TradeRules.price(price), quantity: quantity, tif: timing)
    }
    private var current: Order? {
        guard sourceContext == nil || sourceContext == context else { return nil }
        return store.trading.currentChartOrder(initial, orders: store.orders)
    }
    var body: some View {
        Form {
            if let order = current {
                if order.chartPosition != nil {
                    Section {
                        Button("𝑺𝒖𝒑𝒆𝒓𝒄𝒉𝒂𝒓𝒕𝒔") { store.openOrderChart(order) }
                    }
                }
                Section {
                    LabeledContent("Contract") {
                        if order.option_type == "FUTURE" { Text("\(order.name) · \(order.expiration ?? "") · FUTURE") }
                        else if order.option_type == "STOCK" { SymbolText(symbol: order.displaySymbol) }
                        else { Text(verbatim: order.contractLabel) }
                    }
                    LabeledContent("Action", value: localizedLabel("\(order.action ?? "") TO \(order.intent ?? "OPEN")", locale: locale))
                    if (TradeRules.amendable(order) && !TradeRules.amendmentQuantityLocked(order)) || (TradeRules.chartManageable(order) && (order.filled ?? 0) == 0) {
                        Stepper("Total quantity: \(quantity)", value: $quantity, in: 1...(TradeRules.chartManageable(order) ? (order.option_type == "STOCK" ? 1000 : 10) : max(100, Int(order.quantity ?? 1))))
                    } else { LabeledContent("Quantity", value: order.quantity?.formatted() ?? "—") }
                    LabeledContent("Limit") {
                        if TradeRules.editable(order) || TradeRules.amendable(order) || (TradeRules.chartManageable(order) && (order.filled ?? 0) == 0) {
                            HStack(spacing: 8) {
                                TextField("0.00", text: $price).keyboardType(.decimalPad)
                                    .multilineTextAlignment(.trailing).monospacedDigit()
                                    .accessibilityLabel("Limit price")
                                Button {
                                    pricePicker = PricePickerSnapshot(around: TradeRules.price(price) ?? order.premium ?? 0.01)
                                } label: { Image(systemName: "chevron.up.chevron.down") }
                                    .accessibilityLabel("Limit price")
                            }
                        } else { Text(money(order.premium)) }
                    }
                    if TradeRules.stagedEntryTIFEditable(order) || TradeRules.exitTIFEditable(order) || (TradeRules.amendable(order) && order.tif != "OVERNIGHT") || (TradeRules.chartManageable(order) && (order.filled ?? 0) == 0) {
                        Picker("Time in force", selection: $timing) {
                            Text("DAY").tag("DAY")
                            Text("GTC").tag("GTC")
                            if TradeRules.chartManageable(order), order.option_type == "STOCK", ["BUY", "SELL"].contains(order.action ?? ""), order.order_type == "LMT" || order.tif == "OVERNIGHT" { Text("OVT").tag("OVERNIGHT") }
                        }
                        if TradeRules.chartManageable(order), timing == "OVERNIGHT", order.tif != "OVERNIGHT" {
                            Toggle("Confirm OVT without TP/SL", isOn: $confirmChartOVT)
                        }
                    } else { LabeledContent("Time in force", value: order.timingLabel) }
                    if let session = order.option_session, store.portfolio?.connection?.mode == "paper" {
                        LabeledContent("Trading hours", value: session == "EXTENDED" ? "Extended Hours" : "RTH Only")
                    }
                    LabeledContent("Status", value: localizedLabel(order.ib_status ?? order.status, locale: locale))
                    if let id = order.ib_order_id { LabeledContent("IB order ID", value: String(id)) }
                    if let id = order.perm_id { LabeledContent("Permanent ID", value: String(id)) }
                    if let error = order.error_message, !error.isEmpty { NoticeText(error).foregroundStyle(.orange) }
                }
                header: { SymbolText(symbol: order.displaySymbol) }
                Text(LocalizedStringKey(order.statusExplanation)).font(.caption).foregroundStyle(.secondary)
                if order.external_ib == true && order.chart_order_ref == nil && !TradeRules.exitTIFEditable(order) { Text("IB-managed order. Modify or cancel in IB.").foregroundStyle(.secondary) }
                if TradeRules.exitTIFEditable(order) {
                    Section {
                        Button("Save time in force") {
                            guard !savingExitTIF else { return }
                            let requestedTIF = timing
                            savingExitTIF = true
                            Task { @MainActor in
                                defer { savingExitTIF = false }
                                guard sourceContext == context else { return }
                                _ = await store.trading.amendExitTIF(order, tif: requestedTIF, store: store)
                            }
                        }
                        .disabled(savingExitTIF || timing == order.tif)
                        if savingExitTIF { ProgressView("Saving time in force…") }
                        Text("Applies to this order only. DAY expires at the end of its trading session.").font(.caption).foregroundStyle(.secondary)
                    }
                }
                if TradeRules.editable(order) {
                    if TradeRules.stagedEntryTIFEditable(order), timing != (order.tif ?? "DAY") {
                        Button("Save time in force") {
                            let chosen = timing
                            Task {
                                guard sourceContext == context else { return }
                                _ = await store.trading.saveStagedEntryTIF(order, tif: chosen, store: store)
                                await store.refreshOrders(afterWrite: true)
                            }
                        }
                    }
                    if order.intent != "CLOSE" {
                        Section("Quantity") {
                            Stepper("Contracts: \(quantity)", value: $quantity, in: 1...100)
                            Button("Save quantity") { action = "Save quantity" }
                        }
                    }
                    Section {
                        Button("Execute", systemImage: "paperplane") { if confirmExecution { action = "Execute" } else { perform("Execute") } }
                            .disabled(TradeRules.price(price) == nil || (order.intent != "CLOSE" && Double(quantity) != order.quantity)
                                      || (TradeRules.stagedEntryTIFEditable(order) && timing != (order.tif ?? "DAY")))
                    }
                }
                if order.amendment_pending != nil {
                    Text("Order modification unconfirmed. Verify in IB; do not retry.").foregroundStyle(.orange)
                }
                if TradeRules.amendable(order) {
                    Section {
                        Text("Quantity is the total, including fills. Only the unfilled remainder can change.").font(.caption).foregroundStyle(.secondary)
                        if TradeRules.amendmentQuantityLocked(order) {
                            Text("Quantity is locked; limit price and time in force remain editable.").font(.caption).foregroundStyle(.secondary)
                        }
                        Button("Save changes") { action = "Save changes" }
                            .disabled(TradeRules.price(price) == nil || Double(quantity) <= (order.filled ?? 0))
                    }
                }
                if TradeRules.chartManageable(order) && (order.filled ?? 0) == 0 {
                    Section {
                        Button("Save changes") { action = "Save changes" }
                            .disabled(chartEntryChanges?.isEmpty != false || TradeRules.price(price) == nil || (timing == "OVERNIGHT" && order.tif != "OVERNIGHT" && !confirmChartOVT))
                    }
                }
                if TradeRules.cancelable(order) { Section { Button(TradeRules.protectionCancelable(order) ? "Cancel TP/SL" : "Cancel order", role: .destructive) {
                    if confirmExecution || TradeRules.protectionCancelable(order) { action = "Cancel order" } else { perform("Cancel order") }
                } } }
            } else {
                let record = completed ?? initial
                Section {
                    if ["CALL", "PUT", "C", "P"].contains(record.option_type ?? "") {
                        LabeledContent("Contract") { Text(verbatim: record.contractLabel) }
                    } else {
                        LabeledContent("Contract", value: "\(record.name) · \(record.expiration ?? "") · \(money(record.strike)) · \(record.option_type ?? "")")
                    }
                    LabeledContent("Quantity", value: record.quantity?.formatted() ?? "—")
                    LabeledContent("Limit", value: money(record.premium))
                    LabeledContent("Time in force", value: record.timingLabel)
                    if completed != nil {
                        LabeledContent("Status", value: record.ib_status ?? record.status)
                        Text(LocalizedStringKey(record.statusExplanation)).font(.caption).foregroundStyle(.secondary)
                        LabeledContent("Filled quantity", value: record.filledQuantity?.formatted() ?? "—")
                        OrderFillPrices(order: record)
                        LabeledContent("Last fill time", value: record.fillTimeLabel)
                        LabeledContent("Commission", value: record.commissionLabel)
                    } else {
                        Text("Final result not yet verified. Absence from pending orders does not confirm a fill or cancellation.")
                            .foregroundStyle(.orange)
                    }
                    if let id = record.ib_order_id { LabeledContent("IB order ID", value: String(id)) }
                    if let id = record.perm_id { LabeledContent("Permanent ID", value: String(id)) }
                }
            }
            Section { TradingNotice() }
        }
        .modifier(KeyboardDismissal())
        .disabled(store.trading.busy || store.opportunities.batchRunning || (!store.demo && store.trading.uncertain && !TradeRules.chartManageable(current ?? initial) && !TradeRules.remainderCancelable(current ?? initial) && !TradeRules.protectionCancelable(current ?? initial)))
        .symbolTitle((current ?? completed ?? initial).contractLabel)
        .sheet(item: $pricePicker) { snapshot in
            NavigationStack {
                PriceChoiceList(values: snapshot.values, selected: snapshot.selected) { value in
                        guard let current, (TradeRules.editable(current) || TradeRules.amendable(current) || TradeRules.chartManageable(current)), !store.trading.busy,
                              store.demo || !store.trading.uncertain || TradeRules.chartManageable(current) else { return }
                        price = String(format: "%.2f", value)
                        pricePicker = nil
                }.navigationTitle("Limit price")
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { pricePicker = nil } } }
            }.presentationDetents([.medium, .large])
        }
        .onAppear {
            if sourceContext == nil { sourceContext = context }
            editingSnapshot = current
            confirmChartOVT = false
            price = String(format: "%.2f", current?.premium ?? 0)
            quantity = max(1, Int(current?.quantity ?? 1))
            timing = current?.tif ?? (current?.intent == "CLOSE" ? "GTC" : "DAY")
        }
        .onChange(of: current?.id) {
            if action == "Save changes" { action = nil }
            guard let current else { return }
            editingSnapshot = current
            confirmChartOVT = false
            price = String(format: "%.2f", current.premium ?? 0)
            quantity = max(1, Int(current.quantity ?? 1))
            timing = current.tif ?? "DAY"
        }
        .onChange(of: current?.premium) { _, newValue in
            guard let current, TradeRules.chartManageable(current), let newValue,
                  let baseline = editingSnapshot?.premium,
                  TradeRules.price(price) == Double(String(format: "%.2f", baseline)) || TradeRules.price(price) == newValue else { return }
            price = String(format: "%.2f", newValue)
            editingSnapshot?.premium = newValue
            if action == "Save changes" { action = nil }
        }
        .onChange(of: current?.quantity) { _, newValue in
            guard let current, TradeRules.chartManageable(current), let newValue,
                  Double(quantity) == editingSnapshot?.quantity || Double(quantity) == newValue else { return }
            quantity = Int(newValue)
            editingSnapshot?.quantity = newValue
            if action == "Save changes" { action = nil }
        }
        .onChange(of: current?.tif) { oldValue, newValue in
            if action == "Execute", let current, TradeRules.stagedEntryTIFEditable(current) { action = nil }
            if timing == (oldValue ?? "DAY") || timing == newValue {
                timing = newValue ?? "DAY"
                if let current, TradeRules.chartManageable(current) {
                    editingSnapshot?.tif = newValue
                    if action == "Save changes" { action = nil }
                }
            }
        }
        .confirmationDialog(LocalizedStringKey(action ?? "Confirm"), isPresented: Binding(get: { action != nil }, set: { if !$0 { action = nil } }), titleVisibility: .visible) {
            Button(store.demo ? LocalizedStringKey("Confirm demo action") : "Confirm \(localizedAction)") {
                guard let action else { return }
                perform(action)
                self.action = nil
            }
        } message: {
            if action == "Save changes", let changes = chartEntryChanges {
                Text([
                    (current ?? initial).contractLabel + " · " + localizedLabel(current?.action ?? "", locale: locale),
                    changes.price.map { "Limit " + money($0) },
                    changes.quantity.map { "Total quantity: " + String($0) },
                    changes.tif.map { "Time in force: " + ($0 == "OVERNIGHT" ? "OVT" : $0) },
                    localizedLabel(store.demo ? "Simulation only" : "Connected backend · real orders may execute", locale: locale)
                ].compactMap { $0 }.joined(separator: "\n"))
            } else if action == "Cancel order", let order = current, TradeRules.remainderCancelable(order),
                      let filled = order.filled, let total = order.quantity {
                Text(verbatim: [order.contractLabel,
                    localizedLabel("Filled", locale: locale) + " " + filled.formatted(),
                    localizedLabel("Remaining", locale: locale) + " " + (total - filled).formatted()].joined(separator: " · "))
            } else {
                if action == "Cancel order" && TradeRules.protectionCancelable(current ?? initial) { Text("Both TP and SL will be canceled. The position remains open without protection.") }
                Text("\((current ?? initial).contractLabel) · \(localizedLabel(current?.action ?? "", locale: locale)) \((action == "Save quantity" || action == "Save changes") ? String(quantity) : current?.quantity?.formatted() ?? "")\nLimit \(money((action == "Execute" || action == "Save changes" || action == "Save price") ? TradeRules.price(price) : current?.premium)) · \(action == "Save changes" ? (timing == "OVERNIGHT" ? "OVT" : timing) : (current ?? initial).timingLabel)\n\(localizedLabel(store.demo ? "Simulation only" : "Connected backend · real orders may execute", locale: locale))")
            }
        }
    }
    private func perform(_ action: String) {
        guard let order = current else { return }
        if action == "Cancel order" && TradeRules.remainderCancelable(order) {
            Task {
                _ = await store.trading.cancelFromOrders(order, store: store)
                await store.refreshOrders()
            }
            return
        }
        if action == "Cancel order" && TradeRules.protectionCancelable(order) {
            Task { _ = await store.trading.cancelFromOrders(order, store: store) }
            return
        }
        if TradeRules.chartManageable(order) {
            guard action == "Cancel order" || action == "Save changes" else { return }
            guard action != "Save changes" || TradeRules.price(price) != nil else { return }
            let baseline = action == "Save changes" ? editingSnapshot : order
            guard let baseline, baseline.id == order.id, baseline.chart_order_ref == order.chart_order_ref,
                  baseline.chart_group_id == order.chart_group_id, baseline.chart_con_id == order.chart_con_id,
                  baseline.ib_order_id == order.ib_order_id, baseline.perm_id == nil || baseline.perm_id == order.perm_id else {
                store.trading.message = "Order changed. Reopen it to review its terms."
                return
            }
            let requestedPrice = TradeRules.price(price)
            let requestedQuantity = quantity, requestedTIF = timing, removeProtection = confirmChartOVT
            Task {
                _ = await store.trading.manageChartEntry(baseline, operation: action == "Cancel order" ? "cancel" : "amend", price: action == "Save changes" ? requestedPrice : nil, quantity: action == "Save changes" ? requestedQuantity : nil, tif: action == "Save changes" ? requestedTIF : nil, confirmRemoveProtection: removeProtection, store: store)
                await store.refreshOrders()
            }
            return
        }
        guard let id = order.id.local else { return }
        if action == "Save changes" {
            guard TradeRules.amendable(order), let snapshot = editingSnapshot,
                  TradeRules.unchanged(order, since: snapshot), let limit = TradeRules.price(price),
                  Double(quantity) > (order.filled ?? 0),
                  !TradeRules.amendmentQuantityLocked(order) || Double(quantity) == order.quantity else { return }
            let expected: [String: Any] = ["quantity": snapshot.quantity ?? 0, "premium": snapshot.premium ?? 0,
                "tif": snapshot.tif ?? (snapshot.intent == "CLOSE" ? "GTC" : "DAY")]
            let body: [String: Any] = ["quantity": quantity, "premium": limit, "tif": timing, "expected": expected]
            Task {
                let success = await store.trading.write("api/options/order/\(id)/amend", method: "PUT", body: body, store: store)
                await store.refresh()
                if success { editingSnapshot = current }
            }
            return
        }
        guard action == "Cancel order" ? TradeRules.cancelable(order) : TradeRules.editable(order) else { return }
        guard action != "Save quantity" || order.intent != "CLOSE" else { return }
        if action == "Execute" {
            guard TradeRules.price(price) != nil, order.intent == "CLOSE" || Double(quantity) == order.quantity,
                  !TradeRules.stagedEntryTIFEditable(order) || timing == (order.tif ?? "DAY") else { return }
            let requestedPrice = price
            Task { _ = await store.trading.executeWithPrice(order, price: requestedPrice, store: store); await store.refresh() }
            return
        }
        let suffix = action == "Save quantity" ? "quantity" : "premium"
        let path = action == "Execute" ? "api/options/execute/\(id)" : action == "Cancel order" ? "api/options/cancel/\(id)" : "api/options/order/\(id)/\(suffix)"
        let body: [String: Any] = action == "Save price" ? ["premium": TradeRules.price(price) ?? 0] : action == "Save quantity" ? ["quantity": quantity] : [:]
        Task { _ = await store.trading.write(path, method: action.hasPrefix("Save") ? "PUT" : "POST", body: body, store: store); await store.refresh() }
    }
}

struct CloseTicket: View {
    @Environment(\.customPalette) private var customPalette
    @Environment(\.locale) private var locale
    @Environment(\.colorScheme) private var scheme
    let position: Position
    @Environment(WheelStore.self) private var store
    @Environment(\.scenePhase) private var phase
    @State private var state = CloseQuoteState()
    @State private var visible = false
    private var quote: [String: Any]? { state.quote }
    private var price: String { state.price }
    private var quantity: Int { state.quantity }
    private var loading: Bool { state.loading }
    private var error: String? { state.error }
    private var active: Bool { visible && phase == .active && store.selectedTab == "portfolio" && !confirm && !staged }
    @State private var stockTIF = "GTC"
    private var isStock: Bool { position.security_type == "STK" }
    private var timingSupported: Bool {
        !isStock || stockTIF == "GTC" || store.demo ||
            (quote?["stock_tifs"] as? [String] ?? []).contains(stockTIF)
    }
    private var timingLabel: String { stockTIF == "OVERNIGHT" ? "OVT" : stockTIF }
    private var context: String { "\(store.demo)-\(store.address)-\(position.con_id ?? 0)-\(stockTIF)" }
    @State private var confirm = false
    @State private var staged = false
    private var held: Int { state.held }
    var body: some View {
        @Bindable var state = state
        Form {
            Section {
                Text(position.detail)
                LabeledContent("Action", value: "\(quote?["close_action"] as? String ?? "—") TO CLOSE")
                LabeledContent("Account", value: quote?["account_suffix"] as? String ?? "—")
                LabeledContent("Quote") { Text(LocalizedStringKey((quote?["is_frozen"] as? Bool == true) ? "Frozen" : "Check quote time")) }
                LabeledContent("Server snapshot", value: (quote?["quote_time"] as? String)?.replacingOccurrences(of: "T", with: " ") ?? "—")
                if let date = state.receivedAt { LabeledContent("Last refreshed", value: date.formatted(.dateTime.hour().minute().second())) }
                HStack(spacing: 6) {
                    Circle().fill(error == nil ? Color.teal : .orange)
                        .frame(width: 6, height: 6)
                        .opacity(loading ? 0.35 : 1)
                        .accessibilityHidden(true)
                    Text(LocalizedStringKey(active ? "Auto refresh · about 1 second" : "Auto refresh paused"))
                }.font(.caption).foregroundStyle(.secondary)
                HStack { ForEach(["bid", "mid", "ask"], id: \.self) { field in
                    Button { if let value = quote?[field] as? Double, value > 0 { state.markPriceEdited(String(format: "%.2f", value)) } } label: {
                        VStack {
                            Text(LocalizedStringKey(field.capitalized)).underline(false)
                            Text(money(quote?[field] as? Double)).underline(false).monospacedDigit()
                        }.frame(maxWidth: .infinity, minHeight: 44).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                        .foregroundStyle(SpreadValue.color(for: quote?["spread_percent"] as? Double, scheme: scheme, palette: customPalette))
                } }
            }
            header: { SymbolText(symbol: position.symbol) }
            if loading && quote == nil { ProgressView() }
            if let error { Text(LocalizedStringKey("Quote refresh failed. The last quote is not current; staging is disabled.")).foregroundStyle(.orange); NoticeText(error).font(.caption) }
            Section {
                    if isStock {
                        Picker("Time in force", selection: $stockTIF) {
                            Text("DAY").tag("DAY")
                            Text("GTC").tag("GTC")
                            Text("OVT").tag("OVERNIGHT")
                        }
                        if !timingSupported {
                            Text("Update the backend to use stock DAY or OVT orders.")
                                .font(.caption).foregroundStyle(.orange)
                        }
                        if stockTIF == "OVERNIGHT" {
                            Text("OVT · Overnight session only. Requires broker permission and an eligible stock.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
            }
            if held > 0 {
                Section("Close quantity") {
                    if quantity > held { Text("Position quantity changed. Review the close quantity.").foregroundStyle(.orange) }
                    Stepper("\(quantity) of \(held)", value: $state.quantity, in: 1...max(held, quantity))
                    HStack {
                        Button("Half") { state.quantity = max(1, held / 2) }
                        Spacer()
                        Button("Leave runner") { state.quantity = max(1, held - 1) }.disabled(held < 2)
                        Spacer()
                        Button("All") { state.quantity = held }
                    }.buttonStyle(.plain).tint(.cyan)
                        .foregroundStyle(.tint).underline(false)
                    PriceInput(title: "Limit per share", text: Binding(get: { price }, set: { state.markPriceEdited($0) }))
                    LabeledContent("Remaining", value: String(max(0, held - quantity)))
                    LabeledContent("Limit total", value: money(TradeRules.price(price).map { $0 * Double(quantity) * (quote?["multiplier"] as? Double ?? 100) }))
                    if !isStock { LabeledContent("Time in force", value: "GTC") }
                    LabeledContent("Estimated P&L before fees", value: money(TradingMath.closePnL(entry: quote?["avg_cost_per_share"] as? Double, limit: TradeRules.price(price), quantity: quantity, multiplier: quote?["multiplier"] as? Double ?? 100, buy: quote?["close_action"] as? String == "BUY")))
                    LabeledContent("Spread") { SpreadValue(percentage: quote?["spread_percent"] as? Double) }
                }
            }
            Section {
                Button("Refresh quote", systemImage: "arrow.clockwise") { Task { await load() } }.disabled(loading)
                Button { confirm = true } label: {
                    HStack {
                        Text(LocalizedStringKey(staged ? "Staged in Orders" : "Stage close order"))
                        Spacer()
                        Image(systemName: "plus.circle").accessibilityHidden(true)
                    }.contentShape(Rectangle())
                }.disabled(!state.valid || !timingSupported || staged)
                TradingNotice()
            }
        }.navigationTitle(localizedLabel("Close", locale: locale))
        .modifier(KeyboardDismissal())
        .disabled(store.trading.busy || (!store.demo && store.trading.uncertain))
        .onAppear { visible = true }
        .onDisappear { visible = false; state.invalidate() }
        .onChange(of: context) { state.invalidate(clear: true); staged = false }
        .task(id: "\(active)-\(context)") {
            guard active else { state.invalidate(); return }
            await RefreshLoop.run(interval: 1) { await load(); return state.error != nil }
        }
        .confirmationDialog("Stage \(quantity) \(position.symbol) at \(money(TradeRules.price(price))) · \(isStock ? timingLabel : "GTC")?", isPresented: $confirm, titleVisibility: .visible) {
            Button("Stage · Execute separately in Orders") {
                guard let value = TradeRules.price(price), let id = position.con_id, state.valid, timingSupported else { state.error = "Quote expired or quantity changed. Refresh and review before staging."; return }
                var body: [String: Any] = ["con_id": id, "quantity": quantity, "limit_price": value]
                if isStock { body["tif"] = stockTIF }
                Task { staged = await store.trading.write("api/options/close-order", body: body, store: store); await store.refresh(); if staged { store.selectedTab = "orders" } }
            }
        }
    }
    private func load() async {
        guard active, !store.trading.busy else { return }
        let requestedContext = context
        let tradeVersion = store.trading.version
        await state.refresh(fetch: {
            if store.demo {
                let mid = position.security_type == "STK" ? max(0.02, position.market_price ?? 10) : 0.18
                return ["position": position.position, "close_action": position.position < 0 ? "BUY" : "SELL", "bid": mid - 0.01, "mid": mid, "ask": mid + 0.01, "spread_percent": 0.02 / mid * 100, "multiplier": position.security_type == "STK" ? 1.0 : 100.0, "account_suffix": "DEMO", "is_frozen": true, "quote_time": "Demo", "stock_tifs": ["DAY", "GTC", "OVERNIGHT"], "quote_session": stockTIF == "OVERNIGHT" ? "OVERNIGHT" : "REGULAR"]
            }
            let query = isStock ? [URLQueryItem(name: "tif", value: stockTIF)] : []
            let result = try await store.trading.get("api/portfolio/option-position/\(position.con_id ?? 0)/quote", base: store.address, query: query)
            if stockTIF == "OVERNIGHT" && result["quote_session"] as? String != "OVERNIGHT" {
                throw AppError.message("Update the backend to use stock DAY or OVT orders.")
            }
            return result
        }, allowed: { active && context == requestedContext && !store.trading.busy && store.trading.version == tradeVersion })
    }
}

enum SpreadBand {
    case tight, medium, wide, unavailable
    static func classify(_ percentage: Double?) -> SpreadBand {
        guard let percentage, percentage.isFinite, percentage >= 0 else { return .unavailable }
        return percentage <= 10 ? .tight : percentage < 20 ? .medium : .wide
    }
}

enum QuoteMetric {
    case delta, iv
    enum Level { case low, medium, high, unavailable }
    func level(_ value: Double?) -> Level {
        guard let value, value.isFinite else { return .unavailable }
        switch self {
        case .delta:
            guard abs(value) <= 1 else { return .unavailable }
            return abs(value) <= 0.30 ? .low : abs(value) <= 0.70 ? .medium : .high
        case .iv:
            guard value > 0 else { return .unavailable }
            return value <= 30 ? .low : value <= 70 ? .medium : .high
        }
    }
    func formatted(_ value: Double?) -> String {
        guard level(value) != .unavailable, let value else { return "—" }
        return String(format: self == .delta ? "%.2f" : "%.1f%%", value)
    }
}

struct QuoteMetricValue: View {
    @Environment(\.customPalette) private var customPalette
    let metric: QuoteMetric
    let value: Double?
    @Environment(\.colorScheme) private var scheme
    private var color: Color {
        guard metric.level(value) != .unavailable, let value else { return .secondary }
        return customPalette.metric(metric == .delta ? "delta" : "iv", value: metric == .delta ? abs(value) * 100 : value, scheme: scheme)
    }
    var body: some View {
        Text(metric.formatted(value)).monospacedDigit().foregroundStyle(color)
            .modifier(MetricHighFinish(active: metric.level(value) == .high, color: color))
    }
}

struct SpreadValue: View {
    @Environment(\.customPalette) private var customPalette
    let percentage: Double?
    @Environment(\.colorScheme) private var scheme
    static func color(for percentage: Double?, scheme: ColorScheme, palette: CustomPalette = CustomPalette()) -> Color {
        guard SpreadBand.classify(percentage) != .unavailable, let percentage else { return .secondary }
        return palette.metric("spread", value: percentage, scheme: scheme)
    }
    var body: some View {
        Text(SpreadBand.classify(percentage) == .unavailable ? "—" : String(format: "%.1f%%", percentage!))
            .monospacedDigit().foregroundStyle(Self.color(for: percentage, scheme: scheme, palette: customPalette))
            .modifier(MetricHighFinish(active: SpreadBand.classify(percentage) == .wide, color: Self.color(for: percentage, scheme: scheme, palette: customPalette)))
    }
}


/// A confirmed flat lifecycle clears the old chart order, including native
/// holdings whose chart group never had an entry leg.
enum ChartOrderCompletion {
    static func key(_ state: [String: Any]) -> String? {
        guard state["known"] as? Bool == true,
              state["active"] as? Bool == false,
              (state["position"] as? NSNumber)?.doubleValue == 0,
              let reference = state["order_ref"] as? String, !reference.isEmpty else { return nil }
        let status = state["status"] as? String ?? ""
        let closed = (state["close_progress"] as? [String: Any])?["status"] as? String == "completed"
        guard ["done", "canceled"].contains(status) || closed else { return nil }
        let rows = state["orders"] as? [[String: Any]] ?? []
        guard rows.allSatisfy({ ["Filled", "Cancelled", "ApiCancelled", "Inactive"].contains($0["status"] as? String ?? "") }) else { return nil }
        let ids = rows.compactMap { ($0["order_id"] as? NSNumber)?.stringValue }.sorted().joined(separator: ",")
        return reference + ":" + ids
    }
}
