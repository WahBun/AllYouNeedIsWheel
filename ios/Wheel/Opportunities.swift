import SwiftUI

struct PremiumValue: View {
    @Environment(\.customPalette) private var customPalette
    let amount: Double?
    var perSymbol = false
    @Environment(\.colorScheme) private var scheme
    private var premiumColor: Color {
        if perSymbol {
            return scheme == .dark ? Color(red: 1, green: 0.70, blue: 0.81) : Color(red: 0.70, green: 0.24, blue: 0.42)
        }
        return customPalette.color("gain", scheme: scheme, fallback: FinancialColors.gain)
    }
    var body: some View {
        Text(money(amount)).monospacedDigit()
            .foregroundStyle(amount.map { $0.isFinite && $0 > 0 } == true
                ? premiumColor
                : Color.secondary)
    }
}

struct OpportunityPrice: View {
    @Environment(\.customPalette) private var customPalette
    @Environment(\.scenePhase) private var phase
    @State private var visible = false
    @Environment(WheelStore.self) private var store
    let row: OpportunityRow?
    @Environment(\.colorScheme) private var scheme
    var body: some View {
        TimelineView(.animation(minimumInterval: 1, paused: !visible || phase != .active || store.selectedTab != "trade")) { context in
            let fresh = row?.stockQuoteIsFresh(at: context.date, batchFailed: store.opportunities.priceError != nil) == true
            let direction = fresh ? (row?.priceDirection ?? 0) : 0
            HStack(spacing: 6) {
                Text(money(row?.stockPrice)).monospacedDigit()
                    .foregroundStyle(direction > 0 ? customPalette.color("gain", scheme: scheme, fallback: FinancialColors.gain) : direction < 0 ? customPalette.color("loss", scheme: scheme, fallback: FinancialColors.loss) : Color.primary)
                if let change = TradingMath.dailyChange(price: row?.stockPrice, close: row?.previousClose) {
                    Text(String(format: "%+.2f%%", change))
                        .font(.caption).monospacedDigit()
                        .foregroundStyle(!fresh ? Color.secondary : change > 0 ? customPalette.color("gain", scheme: scheme, fallback: FinancialColors.gain) : change < 0 ? customPalette.color("loss", scheme: scheme, fallback: FinancialColors.loss) : Color.secondary)
                }
            }
        }
        .onAppear { visible = true }
        .onDisappear { visible = false }
    }
}

struct OpportunityContractSummary: View {
    let quote: ContractQuote
    let type: String
    let row: OpportunityRow?
    @Environment(\.customPalette) private var palette
    @Environment(\.colorScheme) private var scheme
    @Environment(\.scenePhase) private var phase
    @Environment(WheelStore.self) private var store
    @State private var visible = false
    var body: some View {
        let strike = quote.strike.formatted(.number.grouping(.never).precision(.fractionLength(0...4)))
        let mid = quote.mid.map { String(format: "%.2f", $0) } ?? "—"
        let suffix = TradingMath.daysToExpiration(quote.expiration).map { " · \(max(0, $0))" } ?? ""
        TimelineView(.animation(minimumInterval: 1, paused: !visible || phase != .active || store.selectedTab != "trade")) { context in
            let fresh = row?.error == nil && context.date.timeIntervalSince(row?.updated ?? .distantPast) < 30
            let direction = fresh ? (row?.midDirection ?? 0) : 0
            let color = direction > 0 ? palette.color("gain", scheme: scheme, fallback: FinancialColors.gain)
                : direction < 0 ? palette.color("loss", scheme: scheme, fallback: FinancialColors.loss) : Color.primary
            (Text(verbatim: strike + (type == "CALL" ? "C" : "P"))
             + Text(verbatim: "@" + mid).foregroundColor(color)
             + Text(verbatim: suffix))
        }
        .onAppear { visible = true }
        .onDisappear { visible = false }
    }
}

struct ContractQuote: Decodable, Identifiable {
    var strike: Double
    var expiration: String
    var bid: Double?
    var ask: Double?
    var delta: Double?
    var implied_volatility: Double?
    var contract_open_interest: Int?
    var day_low: Double?
    var day_high: Double?
    var day_range_price: Double?
    var day_range_status: String?
    var id: String { "\(expiration)-\(strike)" }
    var mid: Double? { TradingMath.mid(bid, ask) }
    var openInterestText: String {
        guard let count = contract_open_interest, count >= 0 else { return "—" }
        guard count >= 1_000 else { return String(count) }
        let thousands = Double(count) / 1_000
        return thousands.formatted(.number.locale(Locale(identifier: "en_US_POSIX")).grouping(.never).precision(.fractionLength(0...1))) + "K"
    }
    var spread: Double? { mid.map { ((ask ?? 0) - (bid ?? 0)) / $0 * 100 } }
}

struct OpportunityChartContract: Equatable {
    let ticker: String
    let expiration: String
    let strike: Double
    let right: String

    init?(row: OpportunityRow, preference: OpportunityPreference) {
        guard let quote = row.quote, quote.expiration == preference.expiration,
              let strike = preference.strike ?? row.quote?.strike, strike.isFinite, strike > 0,
              ["CALL", "PUT"].contains(row.type) else { return nil }
        ticker = row.ticker; expiration = preference.expiration
        self.strike = strike; right = row.type == "CALL" ? "C" : "P"
    }

    var query: [URLQueryItem] {
        ["type": "OPT", "q": ticker, "expiration": expiration, "right": right, "strike": String(strike)]
            .map { URLQueryItem(name: $0.key, value: $0.value) }
    }

    func position(conID: Int? = nil) -> Position {
        Position(symbol: ticker, position: 0, security_type: "OPT", strike: strike,
                 expiration: expiration, option_type: right, con_id: conID)
    }

    func resolve(_ response: [String: Any]) throws -> Position {
        let contracts = (response["contracts"] as? [[String: Any]] ?? []).compactMap(ChartInstrument.init)
        guard contracts.count == 1, let contract = contracts.first,
              contract.type == "OPT", contract.symbol == ticker, contract.expiration == expiration,
              contract.right == right, contract.strike == strike else {
            throw AppError.message("Exact contract unavailable. Refresh the quote and try again.")
        }
        return position(conID: contract.id)
    }
}

enum TradingMath {
    static func orderedStrikes(_ values: [Double]) -> [Double] {
        Set(values.filter { $0.isFinite && $0 > 0 }).sorted()
    }
    static func dailyChange(price: Double?, close: Double?) -> Double? {
        guard let price, let close, price.isFinite, close.isFinite, price > 0, close > 0 else { return nil }
        let result = (price / close - 1) * 100
        return result.isFinite ? result : nil
    }
    static func priceDirection(previous: Double?, current: Double?) -> Int {
        guard let previous, let current, previous.isFinite, current.isFinite,
              previous > 0, current > 0 else { return 0 }
        return current > previous ? 1 : current < previous ? -1 : 0
    }
    static func mid(_ bid: Double?, _ ask: Double?) -> Double? {
        guard let bid, let ask, bid.isFinite, ask.isFinite, bid > 0, ask >= bid else { return nil }
        return (bid + ask) / 2
    }
    static func capacity(shares: Double, available: Int?) -> Int {
        guard shares.isFinite, shares >= 0, shares < Double(Int.max) else { return 0 }
        return max(0, min(Int(shares / 100), available ?? 0))
    }
    static func daysToExpiration(_ expiration: String, now: Date = Date()) -> Int? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "America/New_York")
        formatter.dateFormat = "yyyyMMdd"
        formatter.isLenient = false
        let compact = expiration.replacingOccurrences(of: "-", with: "")
        guard let expiry = formatter.date(from: compact), formatter.string(from: expiry) == compact else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = formatter.timeZone
        return calendar.dateComponents([.day], from: calendar.startOfDay(for: now), to: expiry).day
    }
    static func annualized(premium: Double, expiration: String, now: Date = Date()) -> Double? {
        guard let days = daysToExpiration(expiration, now: now), days > 0, premium.isFinite, premium >= 0 else { return nil }
        return premium * 365 / Double(days)
    }
    static func closePnL(entry: Double?, limit: Double?, quantity: Int, multiplier: Double, buy: Bool) -> Double? {
        guard let entry, let limit, entry > 0, limit > 0, quantity > 0, multiplier > 0 else { return nil }
        return (buy ? entry - limit : limit - entry) * Double(quantity) * multiplier
    }
}

struct OpportunityPreference: Codable, Equatable {
    var otm = 10
    var expiration = ""
    var quantity: Int?
    var strike: Double?
}

struct PinnedOpportunity: Codable, Identifiable, Equatable {
    let id: String
    var expiration: String
    var strike: Double
}

@MainActor @Observable
final class OpportunityBook {
    var preferences: [String: OpportunityPreference] = [:]
    var custom: [String] = []
    var excluded: [String] = []
    var removedPuts: [String] = []
    private var removedPrimaries: Set<String> = []
    var pins: [String: [PinnedOpportunity]] = [:]
    var unselected: Set<String> = []
    var rows: [String: OpportunityRow] = [:]
    var strikeLists: [String: (values: [Double], date: Date)] = [:]
    var marketOpen: Bool?
    var priceError: String?
    private var pricesLoading = false
    private var sessionExpires = Date.distantPast
    func invalidateMarketSession() { sessionExpires = .distantPast }
    func allowsAutomaticRefresh(_ store: WheelStore) async -> Bool {
        if store.demo { return true }
        if Date() < sessionExpires { return marketOpen == true }
        let token = generation
        do {
            let data = try await store.trading.get("api/options/market-session", base: store.address)
            guard !Task.isCancelled, token == generation else { return false }
            guard let open = data["is_open"] as? Bool,
                  let server = data["server_time"] as? Double,
                  let transition = data["next_transition"] as? Double,
                  server.isFinite, transition.isFinite, transition > server else {
                throw AppError.message("Market session unavailable")
            }
            marketOpen = open
            sessionExpires = Date().addingTimeInterval(min(30, transition - server))
            return open
        } catch {
            guard !Task.isCancelled, token == generation else { return false }
            marketOpen = nil
            sessionExpires = Date().addingTimeInterval(10)
            return false
        }
    }
    var loading = false
    var batchRunning = false
    private var generation = 0
    private var retryAfter: [String: Date] = [:]
    private var retryFailures: [String: Int] = [:]
    private var stockRecoveryRetried: Set<String> = []
    private var preferenceKey = ""
    struct Saved: Codable {
        var preferences: [String: OpportunityPreference]
        var custom: [String]
        var excluded: [String]
        var removedPuts: [String]?
        var removedPrimaries: Set<String>?
        var pins: [String: [PinnedOpportunity]]?
        var unselected: Set<String>?
    }
    func configure(context: String) {
        generation += 1; rows = [:]; strikeLists = [:]; loading = false
        retryAfter = [:]; retryFailures = [:]; stockRecoveryRetried = []
        pricesLoading = false; priceError = nil
        marketOpen = nil; sessionExpires = .distantPast
        preferenceKey = "opportunities-v1-" + context
        let saved = UserDefaults.standard.data(forKey: preferenceKey).flatMap { try? JSONDecoder().decode(Saved.self, from: $0) }
        preferences = saved?.preferences ?? [:]; custom = saved?.custom ?? []; excluded = saved?.excluded ?? []
        removedPuts = saved?.removedPuts ?? []
        removedPrimaries = saved?.removedPrimaries ?? []
        pins = saved?.pins ?? [:]; unselected = saved?.unselected ?? []
    }
    func save() {
        guard !preferenceKey.isEmpty, let data = try? JSONEncoder().encode(Saved(preferences: preferences, custom: custom, excluded: excluded, removedPuts: removedPuts, removedPrimaries: removedPrimaries, pins: pins, unselected: unselected)) else { return }
        UserDefaults.standard.set(data, forKey: preferenceKey)
    }
    func key(_ ticker: String, _ type: String) -> String { ticker + ":" + type }
    func showsPrimary(_ group: String) -> Bool {
        guard !removedPrimaries.contains(group) else { return false }
        guard let quote = rows[group]?.quote else { return true }
        return !(pins[group] ?? []).contains { $0.expiration == quote.expiration && $0.strike == quote.strike }
    }
    func pin(_ symbol: String, _ type: String, expiration: String, strike: Double) -> String {
        let group = key(symbol, type)
        if let existing = pins[group]?.first(where: { $0.expiration == expiration && $0.strike == strike }) { return existing.id }
        if showsPrimary(group), let quote = rows[group]?.quote, quote.expiration == expiration, quote.strike == strike { return group }
        let pin = PinnedOpportunity(id: UUID().uuidString, expiration: expiration, strike: strike)
        pins[group, default: []].append(pin)
        unselected.insert(pin.id)
        save()
        return pin.id
    }
    func changePrimary(_ symbol: String, type: String, expiration: String, strike: Double) -> String {
        let group = key(symbol, type)
        if let existing = pins[group]?.first(where: { $0.expiration == expiration && $0.strike == strike }) {
            removeCandidate(symbol, type: type)
            return existing.id
        }
        guard !removedPrimaries.contains(group) else { return group }
        var preference = preferences[group] ?? OpportunityPreference()
        preference.expiration = expiration
        preference.strike = strike
        preferences[group] = preference
        save()
        if let quote = rows[group]?.quote, quote.expiration == expiration, quote.strike == strike { return group }
        rows[group]?.quoteRequest = nil
        rows[group]?.quote = nil
        rows[group]?.price = ""
        rows[group]?.manualPrice = false
        rows[group]?.staged = false
        return group
    }
    func removeCandidate(_ symbol: String, type: String, pin: PinnedOpportunity? = nil) {
        let group = key(symbol, type)
        if let pin {
            guard pins[group]?.contains(pin) == true else { return }
            if let quote = rows[group]?.quote, quote.expiration == pin.expiration && quote.strike == pin.strike {
                removedPrimaries.insert(group)
            }
            pins[group]?.removeAll { $0.id == pin.id }
            rows[pin.id] = nil; preferences[pin.id] = nil; retryAfter[pin.id] = nil
            retryFailures[pin.id] = nil; stockRecoveryRetried.remove(pin.id)
            unselected.remove(pin.id)
            if pins[group]?.isEmpty != true || !removedPrimaries.contains(group) {
                save(); return
            }
        }
        // Keep each remaining pin's identity, quantity, inclusion and quote.
        if pins[group]?.isEmpty == false {
            removedPrimaries.insert(group)
        } else {
            removedPrimaries.remove(group)
            rows[group] = nil
            if type == "PUT" {
                custom.removeAll { $0 == symbol }
                if !removedPuts.contains(symbol) { removedPuts.append(symbol) }
                excluded.removeAll { $0 == group }
            } else if !excluded.contains(group) {
                excluded.append(group)
            }
        }
        rows[group]?.quoteRequest = nil
        unselected.remove(group)
        save()
    }
    func toggleSelection(_ id: String) {
        if !unselected.insert(id).inserted { unselected.remove(id) }
        save()
    }
    func selectedRows(_ store: WheelStore, type: String) -> [OpportunityRow] {
        symbols(store, type: type).flatMap { symbol in
            let group = key(symbol, type)
            let ids = (showsPrimary(group) ? [group] : []) + (pins[group] ?? []).map(\.id)
            return ids.compactMap { id -> OpportunityRow? in
                guard !unselected.contains(id) else { return nil }
                return rows[id] ?? OpportunityRow(ticker: symbol, type: type, candidateID: id == group ? nil : id)
            }
        }
    }
    func hasCoverage(_ candidates: [OpportunityRow], store: WheelStore) -> Bool {
        Dictionary(grouping: candidates.filter { $0.type == "CALL" }, by: \.ticker).allSatisfy { symbol, calls in
            let available = min(availableCallContracts(symbol, store: store), Double(calls.map(\.capacity).min() ?? 0))
            return Double(calls.reduce(0) { $0 + $1.quantity }) <= available
        }
    }
    func hasHidden(type: String) -> Bool { excluded.contains { $0.hasSuffix(":" + type) } }
    func restoreHidden(type: String) {
        excluded.removeAll { $0.hasSuffix(":" + type) }
        save()
    }
    func symbols(_ store: WheelStore, type: String) -> [String] {
        let held = (store.portfolio?.positions ?? []).filter { $0.security_type == "STK" && $0.position >= 100 }.map(\.symbol)
        return Set(type == "CALL" ? held : held + custom).filter {
            $0 != "SGOV" && !excluded.contains(key($0, type)) && (type != "PUT" || !removedPuts.contains($0))
        }.sorted()
    }
    func defaultCallQuantity(_ ticker: String, store: WheelStore) -> Int {
        Int(min(100, availableCallContracts(ticker, store: store)))
    }
    private func availableCallContracts(_ ticker: String, store: WheelStore) -> Double {
        let positions = store.portfolio?.positions ?? []
        let shares = positions.filter { $0.symbol == ticker && $0.security_type == "STK" }.reduce(0) { $0 + $1.position }
        guard shares.isFinite, shares > 0 else { return 0 }
        let heldCalls = positions.filter {
            $0.symbol == ticker && $0.security_type == "OPT" && ["CALL", "C"].contains($0.option_type ?? "") && $0.position < 0
        }.reduce(0) { $0 + abs($1.position) }
        let reserved = store.orders.filter {
            $0.name == ticker && ["CALL", "C"].contains($0.option_type ?? "") && $0.action == "SELL"
                && !["filled", "executed", "cancelled", "canceled", "rejected", "inactive"].contains(($0.ib_status ?? $0.status).lowercased())
        }.reduce(0.0) { $0 + max(0, ($1.quantity ?? 0) - ($1.filled ?? 0)) }
        return max(0, floor(shares / 100) - heldCalls - reserved)
    }
    func expirationChoices(_ ticker: String, store: WheelStore) async throws -> [[String: Any]] {
        if store.demo { return [["value": "20261016", "is_default": true], ["value": "20261120"]] }
        return try await store.trading.get("api/options/expirations", base: store.address,
            query: [URLQueryItem(name: "ticker", value: ticker)])["expirations"] as? [[String: Any]] ?? []
    }
    func availableStrikes(_ ticker: String, type: String, expiration: String, store: WheelStore) async throws -> [Double] {
        let key = "\(ticker):\(type):\(expiration)"
        if let saved = strikeLists[key], Date().timeIntervalSince(saved.date) < 1800 { return saved.values }
        let token = generation
        let values: [Double]
        if store.demo {
            values = ticker == "TSLL" ? Array(1...30).map(Double.init) : stride(from: 50.0, through: 150.0, by: 5).map { $0 }
        } else {
            let response = try await store.trading.get("api/options/strikes", base: store.address, query: [
                URLQueryItem(name: "ticker", value: ticker), URLQueryItem(name: "optionType", value: type),
                URLQueryItem(name: "expiration", value: expiration)])
            values = response["strikes"] as? [Double] ?? []
        }
        try Task.checkCancellation()
        guard token == generation else { throw CancellationError() }
        let result = Set(values.filter { $0.isFinite && $0 > 0 }).sorted()
        if !result.isEmpty {
            if strikeLists.count >= 12 { strikeLists.removeAll() }
            strikeLists[key] = (result, Date())
        }
        return result
    }
    func load(_ ticker: String, type: String, store: WheelStore, background: Bool = false, pin: PinnedOpportunity? = nil) async {
        let token = generation
        let tradeVersion = store.trading.version
        let group = key(ticker, type)
        let key = pin?.id ?? group
        func stillListed() -> Bool {
            guard let pin else { return !removedPrimaries.contains(group) }
            return pins[group]?.contains(pin) == true
        }
        guard stillListed() else { return }
        guard rows[key]?.loading != true, !store.trading.busy else { return }
        let previous = rows[key]
        let originalPreference = preferences[key]
        var preference = originalPreference ?? OpportunityPreference()
        if let pin {
            preference.expiration = pin.expiration; preference.strike = pin.strike
        }
        var row = previous ?? OpportunityRow(ticker: ticker, type: type, candidateID: pin?.id)
        let request = UUID()
        row.quoteRequest = request; rows[key] = row
        defer { if rows[key]?.quoteRequest == request { rows[key]?.quoteRequest = nil } }
        do {
            let dates: [[String: Any]]
            if background, !row.dates.isEmpty { dates = row.dates.map { ["value": $0] } }
            else if let pin, let known = rows[group]?.dates, known.contains(pin.expiration) {
                dates = known.map { ["value": $0] }
            } else { dates = try await expirationChoices(ticker, store: store) }
            guard generation == token, !Task.isCancelled else { return }
            row.dates = dates.compactMap { $0["value"] as? String }
            if pin != nil && !row.dates.contains(preference.expiration) {
                throw AppError.message("This contract expiration is unavailable.")
            }
            if !row.dates.contains(preference.expiration) {
                preference.expiration = (dates.first { $0["is_default"] as? Bool == true } ?? dates.first)?["value"] as? String ?? ""
                preference.strike = nil
            }
            guard !preference.expiration.isEmpty else { throw AppError.message("No expiration available.") }
            let shares = (store.portfolio?.positions ?? []).filter { $0.symbol == ticker && $0.security_type == "STK" }.reduce(0) { $0 + $1.position }
            row.shares = shares
            row.quote = nil
            if store.demo {
                row.stockPrice = ticker == "TSLL" ? 10.25 : 92.5
                row.previousClose = ticker == "TSLL" ? 10 : 94
                row.quote = ContractQuote(strike: preference.strike ?? (row.stockPrice! * (1 + (type == "CALL" ? 1 : -1) * Double(preference.otm) / 100)).rounded(), expiration: preference.expiration, bid: 0.25, ask: 0.29, delta: type == "CALL" ? 0.23 : -0.19, implied_volatility: 45, contract_open_interest: 12_800, day_low: 0.21, day_high: 0.32, day_range_price: 0.27, day_range_status: "live")
                row.capacity = TradingMath.capacity(shares: shares, available: Int(shares / 100))
            } else {
                var query = [URLQueryItem(name: "tickers", value: ticker), URLQueryItem(name: "optionType", value: type), URLQueryItem(name: "otm", value: String(preference.otm)), URLQueryItem(name: "expiration", value: preference.expiration)]
                if let strike = preference.strike { query.append(URLQueryItem(name: "strike", value: String(strike))) }
                let result = try await store.trading.get("api/options/otm", base: store.address, query: query)
                guard let item = (result["data"] as? [String: [String: Any]])?[ticker] else { throw AppError.message("Option data unavailable.") }
                row.stockPrice = item["stock_price"] as? Double
                row.previousClose = item["previous_close"] as? Double
                row.capacity = TradingMath.capacity(shares: shares, available: item["covered_call_capacity"] as? Int)
                if let value = (item[type == "CALL" ? "calls" : "puts"] as? [[String: Any]])?.first {
                    row.quote = try JSONDecoder().decode(ContractQuote.self, from: JSONSerialization.data(withJSONObject: value))
                }
                guard row.quote != nil else { throw AppError.message(item["error"] as? String ?? "No matching option quote.") }
                if let strike = preference.strike {
                    guard row.quote?.strike == strike, row.quote?.expiration == preference.expiration else {
                        throw AppError.message("Selected contract unavailable. Refresh before staging.")
                    }
                }
            }
            guard generation == token, !Task.isCancelled, tradeVersion == store.trading.version,
                  !store.trading.busy, preferences[key] == originalPreference, rows[key]?.quoteRequest == request, stillListed() else { return }
            if previous?.quote?.id == row.quote?.id, previous?.manualPrice == true {
                row.price = previous?.price ?? ""; row.manualPrice = true
            } else { row.price = row.quote?.mid.map { String(format: "%.2f", $0) } ?? ""; row.manualPrice = false }
            if type == "CALL" {
                let requested = pin == nil ? (row.manualQuantity ? row.quantity : row.capacity) : (preference.quantity ?? 1)
                row.quantity = min(100, row.capacity, requested)
            } else {
                row.quantity = max(1, min(100, preference.quantity ?? (pin == nil && shares >= 100 ? Int(shares / 100) : 1)))
            }
            row.priceDirection = TradingMath.priceDirection(previous: previous?.stockPrice, current: row.stockPrice)
            row.midDirection = previous?.quote?.id == row.quote?.id
                ? TradingMath.priceDirection(previous: previous?.quote?.mid, current: row.quote?.mid) : 0
            row.updated = Date()
            row.entryTIF = "DAY"
            row.optionSession = "RTH"
            if previous?.quote != nil, let latest = rows[key] {
                if latest.quote?.id == row.quote?.id {
                    row.entryTIF = latest.entryTIF
                    if store.portfolio?.connection?.extended_option_symbols?.contains(row.ticker) == true {
                        row.optionSession = latest.optionSession
                    }
                }
                if type != "CALL" {
                    row.quantity = latest.quantity
                } else if latest.staged || latest.manualQuantity {
                    // Preserve an edited/staged amount, while still respecting refreshed coverage.
                    row.quantity = min(max(0, latest.quantity), min(100, row.capacity))
                    row.manualQuantity = latest.manualQuantity
                }
                row.staged = latest.quote?.id == row.quote?.id && latest.staged
                if latest.manualPrice, latest.quote?.id == row.quote?.id {
                    row.price = latest.price; row.manualPrice = true
                }
            }
            if let latest = rows[key], latest.stockUpdated != nil {
                row.stockPrice = latest.stockPrice; row.previousClose = latest.previousClose
                row.priceDirection = latest.priceDirection; row.stockUpdated = latest.stockUpdated
            }
            if let order = activeEntry(row, orders: store.orders) {
                row.staged = true
                row.entryTIF = order.tif ?? "DAY"
                row.optionSession = order.option_session ?? "RTH"
            }
            if row.staged { row.followMarketPrice() }
            row.error = nil
            if preferences[key] != preference { preferences[key] = preference; save() }
        } catch {
            row = rows[key] ?? row
            row.error = connectionMessage(error)
        }
        guard generation == token, !Task.isCancelled, tradeVersion == store.trading.version,
              !store.trading.busy, rows[key]?.quoteRequest == request, stillListed() else { return }
        row.quoteRequest = nil; rows[key] = row
    }
    func refreshPrices(_ symbols: [String], type: String, store: WheelStore) async -> Bool {
        guard !pricesLoading, !symbols.isEmpty, !store.demo, !store.trading.busy else { return false }
        pricesLoading = true
        let token = generation
        defer { if token == generation { pricesLoading = false } }
        do {
            let result = try await store.trading.get("api/options/stock-quotes", base: store.address,
                query: [URLQueryItem(name: "tickers", value: symbols.joined(separator: ","))])
            guard token == generation, !Task.isCancelled else { return false }
            guard let data = result["data"] as? [String: [String: Any]] else {
                throw AppError.message("Stock quotes unavailable")
            }
            // Publish the whole batch together, without waiting for option quotes.
            let sampledAt = Date()
            for symbol in symbols {
                guard let item = data[symbol], let price = item["stock_price"] as? Double,
                      price.isFinite, price > 0 else { continue }
                let rowKey = key(symbol, type)
                var row = rows[rowKey] ?? OpportunityRow(ticker: symbol, type: type)
                row.priceDirection = TradingMath.priceDirection(previous: row.stockPrice, current: price)
                row.stockPrice = price
                row.previousClose = item["previous_close"] as? Double
                row.stockUpdated = sampledAt
                // Wake a missing-underlying failure once per error streak. Repeated
                // stock responses must not disable backoff for a persistent failure.
                if row.error == "Unable to obtain valid stock price",
                   stockRecoveryRetried.insert(rowKey).inserted {
                    retryAfter[rowKey] = nil
                }
                rows[rowKey] = row
            }
            priceError = nil
            return false
        } catch {
            guard token == generation, !Task.isCancelled else { return false }
            priceError = connectionMessage(error)
            return true
        }
    }
    func refreshAll(type: String, store: WheelStore, background: Bool = false, onlyMissing: Bool = false) async {
        guard !loading else { return }; loading = true
        let token = generation
        defer { if token == generation { loading = false } }
        for symbol in symbols(store, type: type) {
            guard token == generation, !Task.isCancelled else { return }
            for pin in [nil] + (pins[key(symbol, type)] ?? []).map(Optional.some) {
                let rowKey = pin?.id ?? key(symbol, type)
                if onlyMissing, rows[rowKey]?.quote?.mid != nil, rows[rowKey]?.error == nil { continue }
                if background, let retry = retryAfter[rowKey], retry > Date() { continue }
                await load(symbol, type: type, store: store, background: background, pin: pin)
                guard token == generation, !Task.isCancelled else { return }
                if rows[rowKey]?.error == nil {
                    retryAfter[rowKey] = nil
                    retryFailures[rowKey] = nil
                    stockRecoveryRetried.remove(rowKey)
                } else {
                    let failures = min(5, (retryFailures[rowKey] ?? 0) + 1)
                    retryFailures[rowKey] = failures
                    retryAfter[rowKey] = Date().addingTimeInterval(RefreshLoop.delay(elapsed: 0, failed: true, consecutiveFailures: failures))
                }
            }
        }
    }
    func stage(_ row: OpportunityRow, store: WheelStore) async -> Bool {
        guard !unselected.contains(row.id), row.candidateID != nil || showsPrimary(row.id), hasCoverage([row], store: store) else { return false }
        if let order = activeEntry(row, orders: store.orders) {
            rows[row.id]?.staged = true
            rows[row.id]?.entryTIF = order.tif ?? "DAY"
            rows[row.id]?.optionSession = order.option_session ?? "RTH"
            rows[row.id]?.followMarketPrice()
            return false
        }
        guard row.canStage, let current = rows[row.id], current.canStage,
              current.quote?.id == row.quote?.id, current.price == row.price, current.quantity == row.quantity, current.entryTIF == row.entryTIF, current.optionSession == row.optionSession,
              let quote = row.quote, let price = TradeRules.price(row.price) else { return false }
        if row.optionSession == "EXTENDED", store.portfolio?.connection?.extended_option_symbols?.contains(row.ticker) != true {
            store.trading.message = "Verify the Paper connection and review trading hours."
            return false
        }
        let token = generation
        let result = await store.trading.write("api/options/order", body: ["ticker": row.ticker, "action": "SELL", "option_type": row.type, "strike": quote.strike, "expiration": quote.expiration, "quantity": row.quantity, "premium": price, "tif": row.entryTIF, "option_session": row.optionSession], store: store)
        if result && token == generation && rows[row.id]?.quote?.id == quote.id {
            rows[row.id]?.staged = true
            rows[row.id]?.followMarketPrice()
        }
        return result
    }
    func activeEntry(_ row: OpportunityRow, orders: [Order]) -> Order? {
        guard let quote = row.quote else { return nil }
        return orders.first {
            $0.name.uppercased() == row.ticker.uppercased() && $0.action?.uppercased() == "SELL" &&
            $0.intent?.uppercased() != "CLOSE" && $0.option_type?.uppercased() == row.type.uppercased() &&
            $0.strike == quote.strike && $0.expiration == quote.expiration &&
            !["canceled", "cancelled", "apicancelled", "rejected", "filled", "executed"].contains($0.status.lowercased())
        }
    }
    func synchronizeEntries(orders: [Order]) {
        for rowKey in Array(rows.keys) {
            guard let current = rows[rowKey], current.quote != nil else { continue }
            var row = current
            let active = activeEntry(row, orders: orders)
            row.staged = active != nil
            if row.staged || current.staged {
                row.entryTIF = active?.tif ?? "DAY"
                row.optionSession = active?.option_session ?? "RTH"
            }
            if row.staged { row.followMarketPrice() }
            if row.entryTIF != current.entryTIF || row.optionSession != current.optionSession || row.staged != current.staged || row.manualPrice != current.manualPrice || row.price != current.price {
                rows[rowKey] = row
            }
        }
    }
    func confirmCancellation(_ order: Order, remaining: [Order]) {
        guard order.action == "SELL", order.intent != "CLOSE", order.isRollover != true,
              let type = order.option_type else { return }
        let group = key(order.name, type)
        for rowKey in [group] + (pins[group] ?? []).map(\.id) {
            if let row = rows[rowKey], row.quote?.strike == order.strike, row.quote?.expiration == order.expiration {
                let active = activeEntry(row, orders: remaining.filter { $0.id != order.id })
                rows[rowKey]?.staged = active != nil
                rows[rowKey]?.entryTIF = active?.tif ?? "DAY"
                rows[rowKey]?.optionSession = active?.option_session ?? "RTH"
            }
        }
    }
    func stageAndOpenOrders(_ snapshots: [OpportunityRow], store: WheelStore) async {
        guard !batchRunning, !store.trading.busy, !snapshots.isEmpty else { return }
        guard snapshots.allSatisfy({ snapshot in
            guard let current = rows[snapshot.id] else { return false }
            return !unselected.contains(current.id) && current.canStage && current.quote?.id == snapshot.quote?.id
                && current.price == snapshot.price && current.quantity == snapshot.quantity
                && current.entryTIF == snapshot.entryTIF && current.optionSession == snapshot.optionSession && activeEntry(current, orders: store.orders) == nil
        }) else { return }
        guard hasCoverage(snapshots, store: store) else {
            store.trading.message = "Selected calls exceed the available share coverage."
            return
        }
        batchRunning = true
        defer { batchRunning = false }
        let token = generation
        var added = false
        for row in snapshots {
            guard token == generation, await stage(row, store: store) else { break }
            added = true
        }
        if added, token == generation {
            store.selectedTab = "orders"
            await store.refreshOrders()
        }
    }
}

struct OpportunityRow: Identifiable {
    var ticker: String
    var type: String
    var candidateID: String? = nil
    var dates: [String] = []
    var quote: ContractQuote?
    var stockPrice: Double?
    var previousClose: Double?
    var midDirection = 0
    var priceDirection = 0
    var shares = 0.0
    var capacity = 0
    var quantity = 1
    var manualQuantity = false
    var entryTIF = "DAY"
    var optionSession = "RTH"
    var price = ""
    var manualPrice = false
    var error: String?
    var quoteRequest: UUID?
    var loading: Bool { quoteRequest != nil }
    var staged = false
    var updated: Date?
    var stockUpdated: Date?
    var id: String { candidateID ?? (ticker + ":" + type) }
    func stockQuoteIsFresh(at now: Date, batchFailed: Bool) -> Bool {
        guard !batchFailed, let price = stockPrice, price.isFinite, price > 0 else { return false }
        // Stock batches and option requests have independent success timestamps.
        if let stockUpdated { return (0..<30).contains(now.timeIntervalSince(stockUpdated)) }
        guard error == nil, let updated else { return false }
        return (0..<30).contains(now.timeIntervalSince(updated))
    }
    var dayRange: PositionDayRange? {
        guard error == nil, let quote, quote.day_low != nil, quote.day_high != nil else { return nil }
        return PositionDayRange(identity: id + ":" + quote.id, low: quote.day_low, high: quote.day_high,
                                price: quote.day_range_price, rangeStatus: quote.day_range_status)
    }
    var canStage: Bool { !staged && error == nil && quote != nil && Date().timeIntervalSince(updated ?? .distantPast) < 30 && TradeRules.price(price) != nil && quantity > 0 && quantity <= 100 && (type != "CALL" || quantity <= capacity) }
    var total: Double? { TradeRules.price(price).map { $0 * 100 * Double(quantity) } }
    var assignmentNotional: Double? { quote.map { $0.strike * 100 * Double(quantity) } }
    mutating func followMarketPrice() {
        manualPrice = false
        price = quote?.mid.map { String(format: "%.2f", $0) } ?? ""
    }
}

extension Array where Element == OpportunityRow {
    func estimate(_ amount: KeyPath<OpportunityRow, Double?>) -> Double? {
        var sum = 0.0
        for row in self {
            guard let value = row[keyPath: amount] else { return nil }
            sum += value
        }
        return sum
    }
}

enum OpportunityTickerInput {
    static func error(for input: String) -> String? {
        let symbol = input.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !symbol.isEmpty else { return "Enter a ticker symbol." }
        guard symbol.range(of: "^[A-Z0-9.-]{1,15}$", options: .regularExpression) != nil else {
            return "Use 1–15 letters, numbers, dots or hyphens."
        }
        guard symbol != "SGOV" else { return "SGOV is not supported for cash-secured puts." }
        return nil
    }
}

private struct CandidateListRow: Identifiable {
    let id: String
    let pin: PinnedOpportunity?
}

struct OpportunitiesView: View {
    @Environment(\.scenePhase) private var phase
    @State private var visible = false
    @State private var titleRowVisible = true
    @Environment(\.locale) private var locale
    @Environment(WheelStore.self) private var store
    @State private var type = "PUT"
    @State private var ticker = ""
    @State private var tickerError: String?
    private var book: OpportunityBook { store.opportunities }
    private var symbols: [String] { book.symbols(store, type: type) }
    @State private var editor: CandidatePickerContext?
    @State private var focusedCandidate: String?
    private var comparing: Bool { symbols.contains { !(book.pins[book.key($0, type)] ?? []).isEmpty } }
    private var autoRefresh: Bool { visible && phase == .active && store.selectedTab == "trade" && !book.batchRunning && !store.trading.busy }
    private var titleActions: some View {
        HStack(spacing: 8) {
            Button {
                store.openTradeChart(store.portfolio?.positions.first(where: { $0.security_type == "STK" && ($0.con_id ?? 0) > 0 }) ?? Position(symbol: "Chart", position: 0, security_type: "STK"), resumeLast: true)
            } label: {
                Image(systemName: "chart.xyaxis.line")
                    .frame(width: 44, height: 44).contentShape(Rectangle())
            }.accessibilityLabel("Open recent chart")

            if book.hasHidden(type: type) {
                Button {
                    book.restoreHidden(type: type)
                } label: {
                    Image(systemName: "eye")
                        .frame(width: 44, height: 44).contentShape(Rectangle())
                }.accessibilityLabel("Restore hidden opportunity tickers")
                    .help("Restore hidden opportunity tickers")
            }
        }
        // Match the original toolbar icons, including on iOS 18 where a list
        // section header otherwise supplies a bordered button style.
        .buttonStyle(.plain)
        .font(.title2)
        .foregroundStyle(.tint)
    }

    var body: some View {
        candidateList
            .sheet(item: $editor) { request in
                CandidateContractPicker(symbol: request.symbol, type: type, initial: request.pin, editingPrimary: request.editingPrimary) { expiration, strike in
                    let id: String
                    if request.editingPrimary {
                        id = book.changePrimary(request.symbol, type: type, expiration: expiration, strike: strike)
                    } else {
                        id = book.pin(request.symbol, type, expiration: expiration, strike: strike)
                        if let previous = request.pin, previous.id != id {
                            book.removeCandidate(request.symbol, type: type, pin: previous)
                        }
                    }
                    editor = nil
                    focusedCandidate = id
                    if let pin = book.pins[book.key(request.symbol, type)]?.first(where: { $0.id == id }) {
                        Task { await book.load(request.symbol, type: type, store: store, pin: pin) }
                    } else if request.editingPrimary {
                        Task { await book.load(request.symbol, type: type, store: store) }
                    }
                }
            }
            .onChange(of: "\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")") {
                editor = nil; focusedCandidate = nil
            }
            .task(id: focusedCandidate) {
                guard focusedCandidate != nil else { return }
                do { try await Task.sleep(for: .seconds(2)); focusedCandidate = nil } catch {}
            }
    }

    private func addButton(_ symbol: String) -> some View {
        Button { editor = CandidatePickerContext(symbol: symbol) } label: {
            Image(systemName: "plus").frame(minWidth: 32, minHeight: 44)
        }.buttonStyle(.borderless).accessibilityLabel("Add contract for \(symbol)")
    }

    private func hideButton(_ group: String) -> some View {
        Button {
            if !book.excluded.contains(group) { book.excluded.append(group); book.save() }
        } label: {
            Image(systemName: "eye.slash")
        }.tint(.indigo).accessibilityLabel("Hide")
    }

    private func candidate(_ symbol: String, pin: PinnedOpportunity?, hasPins: Bool, comparing: Bool) -> some View {
        let group = book.key(symbol, type)
        let id = pin?.id ?? group
        let row = book.rows[id]
        let displayQuantity = row?.quantity ?? (type == "CALL" ? book.defaultCallQuantity(symbol, store: store) : 1)
        return HStack(spacing: 6) {
            if comparing || book.unselected.contains(id) {
                Button { book.toggleSelection(id) } label: {
                    Image(systemName: book.unselected.contains(id) ? "circle" : "checkmark.circle.fill")
                        .frame(minWidth: 30, minHeight: 44)
                }.buttonStyle(.borderless)
                    .accessibilityIdentifier("include-" + id)
                    .accessibilityLabel("Include contract in estimates")
                    .accessibilityValue(book.unselected.contains(id) ? "Off" : "On")
            }
            candidateContent(symbol, pin: pin, row: row, displayQuantity: displayQuantity)
        }
        .listRowBackground(focusedCandidate == id ? Color.accentColor.opacity(0.16) : nil)
        .swipeActions(edge: .leading, allowsFullSwipe: false) {
            if hasPins {
                Button {
                    editor = CandidatePickerContext(symbol: symbol, pin: pin, editingPrimary: pin == nil)
                } label: {
                    Image(systemName: "pencil")
                }.tint(.blue).accessibilityLabel("Change contract")
            } else {
                hideButton(group)
            }
            if hasPins || type == "PUT" {
                Button(role: .destructive) {
                    book.removeCandidate(symbol, type: type, pin: pin)
                } label: {
                    Image(systemName: "trash")
                }.tint(.red).accessibilityLabel(hasPins ? "Remove contract" : "Remove")
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            if let row, row.canStage, !book.unselected.contains(id), !store.trading.busy, !book.batchRunning,
               store.demo || !store.trading.uncertain {
                Button("Stage entry", systemImage: "plus.circle") {
                    Task { await book.stageAndOpenOrders([row], store: store) }
                }.tint(.teal)
            }
        }
    }

    private func candidateContent(_ symbol: String, pin: PinnedOpportunity?,
                                  row: OpportunityRow?, displayQuantity: Int) -> some View {
        ExpandableRangeRow(range: row?.dayRange, detailsHint: "Open contract details") {
            OpportunityDetail(ticker: symbol, type: type, pin: pin).navigationBarTitleDisplayMode(.large)
        } content: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text(ContractLabel.expiry(row?.quote?.expiration ?? pin?.expiration ?? ""))
                        .font(.caption.weight(.semibold))
                    Text(verbatim: String(-abs(displayQuantity)))
                        .font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        .accessibilityLabel(Text("Quantity")).accessibilityValue(String(-abs(displayQuantity)))
                    if let quote = row?.quote {
                        OpportunityContractSummary(quote: quote, type: type, row: row)
                            .font(.caption).monospacedDigit()
                    } else if let pin {
                        Text(verbatim: pin.strike.formatted() + (type == "CALL" ? "C" : "P")).font(.caption)
                    }
                    Spacer(minLength: 2)
                    PremiumValue(amount: row?.total, perSymbol: true).font(.body.weight(.semibold))
                }
                .lineLimit(1).minimumScaleFactor(0.75)
                if let quote = row?.quote {
                    OpportunityMetrics(quote: quote)
                }
                if row?.quote != nil {
                    if type == "CALL" && row?.capacity == 0 {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Image(systemName: "exclamationmark.triangle.fill").accessibilityHidden(true)
                            Text("Coverage already reserved")
                        }
                            .font(.caption).foregroundStyle(.orange)
                    } else if row?.staged == true {
                        Text("Staged in Orders").font(.caption).foregroundStyle(.secondary)
                    }
                } else if row?.loading == true { ProgressView() }
                else { NoticeText(row?.error ?? "Quote not loaded").font(.caption).foregroundStyle(.secondary) }
                if row?.quote != nil, row?.error != nil {
                    Label("STALE", systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.orange)
                }
            }.padding(.vertical, 4)
        }
    }

    private func hasVisibleQuote(_ symbol: String) -> Bool {
        let group = book.key(symbol, type)
        if book.showsPrimary(group), book.rows[group]?.quote != nil { return true }
        return (book.pins[group] ?? []).contains { book.rows[$0.id]?.quote != nil }
    }

    private var candidateList: some View {
        let symbols = self.symbols
        let comparing = self.comparing
        return List {
            HStack(alignment: .center) {
                Text("Trade").font(.largeTitle.bold()).foregroundStyle(Color(uiColor: .label))
                Spacer(minLength: 12)
                titleActions
            }
            .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 0, trailing: 0))
            .listRowBackground(Color.clear)
            .listRowSeparator(.hidden)
            .accessibilityIdentifier("tradeTitleRow")
            if (!store.demo && book.marketOpen != true) || book.priceError != nil {
                Section {
                    MarketSessionNotice()
                    if let error = book.priceError { NoticeText(error).font(.caption).foregroundStyle(.orange) }
                }
            }
            Section {
                Picker("Strategy", selection: $type) { Text("Cash-secured puts").tag("PUT"); Text("Covered calls").tag("CALL") }.pickerStyle(.segmented)
                if type == "PUT" {
                    HStack {
                        TextField("Add ticker", text: $ticker).textInputAutocapitalization(.characters).autocorrectionDisabled()
                        Button("Add", systemImage: "plus") {
                            let symbol = ticker.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
                            tickerError = OpportunityTickerInput.error(for: ticker)
                            guard tickerError == nil else { return }
                            book.custom = Array(Set(book.custom + [symbol])).sorted()
                            book.excluded.removeAll { $0 == book.key(symbol, type) }
                            book.removedPuts.removeAll { $0 == symbol }; book.save(); ticker = ""
                            if book.marketOpen == false {
                                Task { await book.load(symbol, type: "PUT", store: store) }
                            }
                        }.labelStyle(.iconOnly)
                            .frame(minWidth: 44, minHeight: 44)
                            .help("Add")
                            .disabled(ticker.isEmpty)
                    }
                    .onChange(of: ticker) { _, _ in tickerError = nil }
                    if let tickerError {
                        NoticeText(tickerError).font(.caption).foregroundStyle(.orange)
                    }
                }
                if book.loading && !symbols.isEmpty && !symbols.contains(where: hasVisibleQuote) {
                    ProgressView("Loading opportunities…")
                }
            }
            ForEach(symbols, id: \.self) { symbol in
                let group = book.key(symbol, type)
                let pins = book.pins[group] ?? []
                Section {
                    HStack {
                        SymbolText(symbol: symbol, textStyle: .headline).font(.headline)
                        Spacer()
                        OpportunityPrice(row: book.rows[group] ?? pins.first.flatMap { book.rows[$0.id] })
                        addButton(symbol)
                    }
                    .swipeActions(edge: .leading, allowsFullSwipe: false) { hideButton(group) }
                    let primary = book.showsPrimary(group) ? [CandidateListRow(id: group, pin: nil)] : []
                    let candidates = primary + pins.map { CandidateListRow(id: $0.id, pin: $0) }
                    ForEach(candidates) { item in
                        candidate(symbol, pin: item.pin, hasPins: !pins.isEmpty, comparing: comparing)
                    }
                }
            }
            if symbols.isEmpty { ContentUnavailableView("No opportunities", systemImage: "list.bullet.rectangle") }
            Section("Selected-contract estimates") {
                let selected = book.selectedRows(store, type: type)
                let unstaged = selected.filter { !$0.staged }
                let ready = unstaged.filter(\.canStage)
                let incompleteSelection = comparing && ready.count != unstaged.count
                LabeledContent("Premium") { PremiumValue(amount: selected.estimate(\.total)) }
                if type == "PUT" {
                    LabeledContent("Assignment notional", value: money(selected.estimate(\.assignmentNotional)))
                }
                if incompleteSelection {
                    Text("Refresh or uncheck unavailable contracts before staging.").font(.caption).foregroundStyle(.secondary)
                } else if !book.hasCoverage(ready, store: store) {
                    Text("Selected calls exceed the available share coverage.").font(.caption).foregroundStyle(.orange)
                }
                Button {
                    let snapshot = ready
                    Task { await book.stageAndOpenOrders(snapshot, store: store) }
                } label: {
                    HStack {
                        Text("Stage selected (\(incompleteSelection ? unstaged.count : ready.count))")
                        Spacer()
                        Image(systemName: "plus.circle").accessibilityHidden(true)
                    }.contentShape(Rectangle())
                }.disabled(ready.isEmpty || incompleteSelection || !book.hasCoverage(ready, store: store) || store.trading.busy || book.batchRunning || (!store.demo && store.trading.uncertain))
            }
            Section { TradingNotice() }
        }
        .contentMargins(.top, 0, for: .scrollContent)
        .listSectionSpacing(12)
        .navigationTitle(localizedLabel("Trade", locale: locale))
        .navigationBarTitleDisplayMode(.inline)
        .onScrollGeometryChange(for: Bool.self) { $0.contentOffset.y + $0.contentInsets.top < 44 } action: { _, visible in titleRowVisible = visible }
        .toolbar {
            ToolbarItem(placement: .principal) {
                if titleRowVisible { Color.clear.frame(width: 1, height: 1) }
                else { Text("Trade").font(.headline) }
            }
            if !titleRowVisible {
                ToolbarItem(placement: .topBarTrailing) { titleActions }
            }
        }
        .refreshable {
            _ = await book.refreshPrices(symbols, type: type, store: store)
            await book.refreshAll(type: type, store: store)
        }
        .onAppear { visible = true }
        .onDisappear { visible = false }
        .task(id: "prices-\(autoRefresh)-\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(type)") {
            guard autoRefresh, !store.demo else { return }
            var lastSample = Date.distantPast
            await RefreshLoop.run {
                let marketOpen = await book.allowsAutomaticRefresh(store)
                guard marketOpen || Date().timeIntervalSince(lastSample) >= 30 else { return false }
                lastSample = Date()
                return await book.refreshPrices(book.symbols(store, type: type), type: type, store: store)
            }
        }
        .task(id: "\(autoRefresh)-\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(type)-\(symbols.joined(separator: ","))") {
            guard autoRefresh else { return }
            book.invalidateMarketSession()
            var lastRecovery = Date.distantPast
            await RefreshLoop.run {
                let marketOpen = await book.allowsAutomaticRefresh(store)
                if !marketOpen {
                    guard book.marketOpen == false, Date().timeIntervalSince(lastRecovery) >= 30 else { return false }
                    lastRecovery = Date()
                }
                await book.refreshAll(type: type, store: store, background: true, onlyMissing: !marketOpen)
                return false
            }
        }

    }
}

struct OpportunityMetrics: View {
    let quote: ContractQuote
    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) { metrics; openInterest }.fixedSize(horizontal: true, vertical: false)
            VStack(alignment: .leading, spacing: 4) {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 12) { metrics }.fixedSize(horizontal: true, vertical: false)
                    VStack(alignment: .leading, spacing: 4) { metrics }
                }
                openInterest
            }
        }.font(.caption).monospacedDigit()
    }
    @ViewBuilder private var metrics: some View {
        delta
        spread
        iv
    }
    private var openInterest: some View {
        Text(verbatim: quote.openInterestText).foregroundStyle(.secondary)
            .accessibilityLabel(Text("Open interest"))
            .accessibilityValue(Text(verbatim: quote.contract_open_interest.map { $0.formatted() } ?? "—"))
    }
    private var spread: some View {
        SpreadValue(percentage: quote.spread)
            .accessibilityLabel(Text("Spread"))
            .accessibilityValue(quote.spread.map { String(format: "%.1f%%", $0) } ?? "—")
    }
    private var delta: some View {
        QuoteMetricValue(metric: .delta, value: quote.delta)
            .accessibilityLabel(Text("Delta"))
            .accessibilityValue(QuoteMetric.delta.formatted(quote.delta))
    }
    private var iv: some View {
        QuoteMetricValue(metric: .iv, value: quote.implied_volatility)
            .accessibilityLabel(Text("IV"))
            .accessibilityValue(QuoteMetric.iv.formatted(quote.implied_volatility))
    }
}

struct OpportunityDetail: View {
    let ticker: String
    let type: String
    var pin: PinnedOpportunity? = nil
    @Environment(\.scenePhase) private var phase
    @State private var visible = false
    @State private var strikes: [Double] = []
    @State private var strikeError: String?
    @State private var showStrikes = false
    @State private var strikesLoading = false
    @State private var strikeLoadID = UUID()
    @State private var strikeRetry = 0
    @State private var strikeInput = ""
    @State private var chartOpening = false
    @State private var chartError: String?
    @State private var chartRequest: UUID?
    @Environment(WheelStore.self) private var store
    private var book: OpportunityBook { store.opportunities }
    private var key: String { pin?.id ?? book.key(ticker, type) }
    private var row: OpportunityRow { book.rows[key] ?? OpportunityRow(ticker: ticker, type: type) }
    private var preference: OpportunityPreference { book.preferences[key] ?? OpportunityPreference() }
    private var chartContract: OpportunityChartContract? { OpportunityChartContract(row: row, preference: preference) }
    private var autoRefresh: Bool { visible && !showStrikes && phase == .active && store.selectedTab == "trade" && !book.batchRunning && !store.trading.busy }
    var body: some View {
        Form {
            Section {
                Button("𝑺𝒖𝒑𝒆𝒓𝒄𝒉𝒂𝒓𝒕𝒔") { chartRequest = UUID() }
                    .disabled(chartContract == nil || chartOpening)
                if chartOpening { ProgressView("Finding exact contract…") }
                if let chartError { NoticeText(chartError).font(.caption).foregroundStyle(.orange) }
            }
            MarketSessionNotice()
            if let error = book.priceError { NoticeText(error).font(.caption).foregroundStyle(.orange) }
            Section(LocalizedStringKey(type == "CALL" ? "Covered call" : "Cash-secured put")) {
                LabeledContent("Stock price") { OpportunityPrice(row: book.rows[book.key(ticker, type)] ?? row) }
                if let pin {
                    LabeledContent("Expiration", value: ContractLabel.expiry(pin.expiration))
                    LabeledContent("Strike", value: money(pin.strike))
                } else {
                    Picker("Expiration", selection: Binding(get: { preference.expiration }, set: { value in updatePreference { $0.expiration = value; $0.strike = nil } })) {
                        ForEach(row.dates, id: \.self) { Text($0).tag($0) }
                    }
                    LabeledContent("Strike") {
                        Button {
                            strikeInput = (preference.strike ?? row.quote?.strike).map { String(format: "%.2f", $0) } ?? ""
                            showStrikes = true
                        } label: {
                            HStack(spacing: 5) {
                                Text(money(preference.strike ?? row.quote?.strike))
                                Image(systemName: "chevron.up.chevron.down").font(.caption)
                            }
                        }.disabled(preference.expiration.isEmpty)
                    }
                }
                Toggle("Include in estimates", isOn: Binding(get: { !book.unselected.contains(key) }, set: { include in
                    if include == book.unselected.contains(key) { book.toggleSelection(key) }
                }))
                Button("Refresh quote", systemImage: "arrow.clockwise") { Task { await book.load(ticker, type: type, store: store, pin: pin) } }.disabled(row.loading)
                if row.loading && row.quote == nil { ProgressView() }
                if let error = row.error { NoticeText(error).foregroundStyle(.orange) }
            }
            if let quote = row.quote {
                Section("SELL TO OPEN") {
                    LabeledContent("Strike", value: money(quote.strike))
                    LabeledContent("Bid / Ask", value: "\(money(quote.bid)) / \(money(quote.ask))")
                    LabeledContent("Spread") { SpreadValue(percentage: quote.spread) }
                    LabeledContent("Delta") { QuoteMetricValue(metric: .delta, value: quote.delta) }
                    LabeledContent("IV") { QuoteMetricValue(metric: .iv, value: quote.implied_volatility) }
                    if let updated = row.updated { LabeledContent("Retrieved", value: updated.formatted(.dateTime.hour().minute().second())) }
                    Text(LocalizedStringKey(store.demo ? "Demo quote" : store.portfolio?.summary.is_frozen == true ? "Frozen portfolio · verify quote" : "Snapshot quote · verify before execution")).font(.caption).foregroundStyle(.secondary)
                    HStack(spacing: 16) {
                        PriceInput(title: "Limit per share", text: Binding(get: { row.price }, set: { book.rows[key]?.price = $0; book.rows[key]?.manualPrice = true }))
                            .frame(width: 76)
                        Button("Use mid") {
                            book.rows[key]?.price = quote.mid.map { String(format: "%.2f", $0) } ?? ""
                            book.rows[key]?.manualPrice = true
                        }.font(.subheadline).buttonStyle(.borderless)
                            .fixedSize(horizontal: true, vertical: false).disabled(quote.mid == nil)
                        HStack(spacing: 2) {
                            Text("×").foregroundStyle(.secondary).accessibilityHidden(true)
                            Picker("Contracts", selection: Binding(get: { row.quantity }, set: { value in
                                book.rows[key]?.quantity = value
                                book.rows[key]?.manualQuantity = true
                                var pref = preference; pref.quantity = type == "CALL" && pin == nil ? nil : value
                                book.preferences[key] = pref; book.save()
                            })) {
                                ForEach(1...max(1, min(100, type == "CALL" ? row.capacity : 100)), id: \.self) { count in
                                    Text(count.formatted()).tag(count)
                                }
                            }.labelsHidden().pickerStyle(.menu)
                                .accessibilityLabel(Text("Contracts"))
                                .fixedSize(horizontal: true, vertical: false)
                        }
                    }.frame(maxWidth: .infinity, alignment: .center)
                    if type == "CALL" {
                        LabeledContent("Available coverage", value: String(row.capacity))
                        if row.capacity == 0 {
                            HStack(alignment: .firstTextBaseline, spacing: 4) {
                                Image(systemName: "exclamationmark.triangle.fill").accessibilityHidden(true)
                                Text("Coverage already reserved")
                            }.foregroundStyle(.orange)
                        }
                    }
                    LabeledContent("Premium") { PremiumValue(amount: row.total, perSymbol: true) }
                    if type == "PUT" {
                        LabeledContent("Assignment notional", value: money(quote.strike * 100 * Double(row.quantity)))
                        EntryMarginRow(ticker: ticker, expiration: quote.expiration, strike: quote.strike, quantity: row.quantity, price: row.price)
                    }
                    LabeledContent("Annualized premium estimate", value: money(row.total.flatMap { TradingMath.annualized(premium: $0, expiration: quote.expiration) }))
                    if store.portfolio?.connection?.extended_option_symbols?.contains(row.ticker) == true {
                        Picker("Trading hours", selection: Binding(get: { row.optionSession }, set: { choice in
                            guard book.rows[key]?.quote?.id == quote.id else { return }
                            book.rows[key]?.optionSession = choice
                        })) {
                            Text("RTH Only").tag("RTH")
                            Text("Extended Hours").tag("EXTENDED")
                        }.disabled(row.staged || book.batchRunning || store.trading.busy)
                    }
                    Picker("Time in force", selection: Binding(get: { row.entryTIF }, set: { choice in
                        guard book.rows[key]?.quote?.id == quote.id else { return }
                        book.rows[key]?.entryTIF = choice
                    })) {
                        Text("DAY").tag("DAY")
                        Text("GTC").tag("GTC")
                    }.disabled(row.staged || book.batchRunning || store.trading.busy)
                    Button {
                        let snapshot = row
                        Task { await book.stageAndOpenOrders([snapshot], store: store) }
                    } label: {
                        HStack {
                            Text(LocalizedStringKey(row.staged ? "Staged in Orders" : "Stage entry"))
                            Spacer()
                            Image(systemName: "plus.circle").accessibilityHidden(true)
                        }.contentShape(Rectangle())
                    }.disabled(!row.canStage || book.unselected.contains(key) || store.trading.busy || store.opportunities.batchRunning || (!store.demo && store.trading.uncertain))
                }
            }
            Section { TradingNotice() }
        }.symbolTitle(ticker)
        .modifier(KeyboardDismissal())
        .task(id: chartRequest) {
            guard chartRequest != nil, let selected = chartContract else { return }
            chartOpening = true; chartError = nil
            defer { chartOpening = false }
            let address = store.address, demo = store.demo, epoch = store.trading.accountEpoch
            do {
                let position: Position
                if demo {
                    position = selected.position()
                } else {
                    let response = try await store.trading.get("api/portfolio/chart-contracts", base: address, query: selected.query)
                    position = try selected.resolve(response)
                }
                guard !Task.isCancelled, visible, store.selectedTab == "trade",
                      selected == chartContract, address == store.address, demo == store.demo,
                      epoch == store.trading.accountEpoch else { return }
                store.openTradeChart(position)
            } catch {
                guard !Task.isCancelled, visible, selected == chartContract,
                      address == store.address, demo == store.demo, epoch == store.trading.accountEpoch else { return }
                chartError = connectionMessage(error)
            }
        }
        .onAppear { visible = true }
        .onDisappear { visible = false }
        .task(id: "prices-\(autoRefresh)-\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(key)") {
            guard autoRefresh, !store.demo else { return }
            await RefreshLoop.run(interval: 1) {
                guard await book.allowsAutomaticRefresh(store) else { return false }
                return await book.refreshPrices([ticker], type: type, store: store)
            }
        }
        .task(id: "\(autoRefresh)-\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(key)-\(preference.otm)-\(preference.expiration)-\(preference.strike ?? 0)") {
            guard autoRefresh else { return }
            book.invalidateMarketSession()
            var lastRecovery = Date.distantPast
            await RefreshLoop.run(interval: 1) {
                if !(await book.allowsAutomaticRefresh(store)) {
                    guard book.marketOpen == false, row.quote?.mid == nil || row.error != nil,
                          Date().timeIntervalSince(lastRecovery) >= 30 else { return false }
                    lastRecovery = Date()
                }
                await book.load(ticker, type: type, store: store, background: true, pin: pin)
                return row.error != nil
            }
        }
        .sheet(isPresented: $showStrikes) {
            NavigationStack {
                ScrollViewReader { proxy in
                VStack(spacing: 0) {
                    HStack {
                        TextField("Strike", text: $strikeInput).keyboardType(.decimalPad)
                        Button("Done") {
                            guard let value = TradeRules.price(strikeInput), strikes.contains(value) else { return }
                            updatePreference { $0.strike = value }
                            showStrikes = false
                        }.disabled(TradeRules.price(strikeInput).map { !strikes.contains($0) } ?? true)
                    }.padding()
                List {
                    if strikesLoading { ProgressView() }
                    if let strikeError {
                        NoticeText(strikeError).foregroundStyle(.orange)
                        Button("Retry", systemImage: "arrow.clockwise") { strikeRetry += 1 }
                    }
                    ForEach(TradingMath.orderedStrikes(strikes), id: \.self) { value in
                        Button {
                            updatePreference { $0.strike = value }
                            showStrikes = false
                        } label: {
                            HStack {
                                Text(money(value)); Spacer()
                                if value == (preference.strike ?? row.quote?.strike) { Image(systemName: "checkmark") }
                            }
                        }.id(value)
                    }
                }
                }.navigationTitle("Strike")
                    .onAppear { scrollToStrike(proxy) }
                    .onChange(of: strikes) { _, _ in scrollToStrike(proxy) }
                    .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { showStrikes = false } } }
                }
            }.presentationDetents([.medium, .large])
        }
        .task(id: "strikes-\(showStrikes)-\(strikeRetry)-\(store.demo)-\(store.address)-\(store.trading.accountEpoch ?? "")-\(key)-\(preference.expiration)") {
            let requestID = UUID()
            strikeLoadID = requestID
            strikes = []; strikeError = nil; strikesLoading = false
            guard showStrikes, !preference.expiration.isEmpty else { return }
            strikesLoading = true
            defer { if strikeLoadID == requestID { strikesLoading = false } }
            do {
                let next = try await book.availableStrikes(ticker, type: type, expiration: preference.expiration, store: store)
                guard !Task.isCancelled, strikeLoadID == requestID else { return }
                strikes = next
                if strikes.isEmpty { strikeError = "No matching option quote." }
            } catch {
                guard !Task.isCancelled, strikeLoadID == requestID else { return }
                strikeError = connectionMessage(error)
            }
        }

    }
    private func scrollToStrike(_ proxy: ScrollViewProxy) {
        guard let target = preference.strike ?? row.quote?.strike ?? row.stockPrice,
              let nearest = strikes.min(by: { abs($0 - target) < abs($1 - target) }) else { return }
        proxy.scrollTo(nearest, anchor: .center)
    }
    private func updatePreference(_ change: (inout OpportunityPreference) -> Void) {
        var next = preference; change(&next); book.preferences[key] = next; book.save()
        book.rows[key]?.quote = nil; book.rows[key]?.price = ""; book.rows[key]?.staged = false
    }
}

struct MarketSessionNotice: View {
    @Environment(WheelStore.self) private var store
    var body: some View {
        if !store.demo && store.opportunities.marketOpen != true {
            Label(LocalizedStringKey(store.opportunities.marketOpen == false
                ? "Market closed · quotes are not live"
                : "Market hours unavailable · automatic quotes paused"), systemImage: "clock")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}
