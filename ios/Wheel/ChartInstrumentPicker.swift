import SwiftUI
import Observation

struct ChartInstrument: Codable, Identifiable, Equatable {
    let id: Int
    let symbol: String
    let label: String
    let type: String
    let exchange: String
    let expiration: String
    let right: String
    let strike: Double?

    init?(_ value: [String: Any]) {
        guard let id = value["con_id"] as? Int, id > 0,
              let type = value["security_type"] as? String, ["STK", "FUT", "OPT", "IND"].contains(type),
              let label = value["local_symbol"] as? String, !label.isEmpty else { return nil }
        self.id = id; self.type = type; self.label = label
        let suppliedSymbol = value["symbol"] as? String ?? ""
        let terms = type == "OPT" ? ContractLabel.optionName(label) : nil
        exchange = value["exchange"] as? String ?? ""
        let date = value["expiration"] as? String ?? ""
        let side = value["right"] as? String ?? ""
        expiration = type == "OPT" ? (date.isEmpty ? terms?.expiration ?? "" : date.replacingOccurrences(of: "-", with: "")) : date
        right = type == "OPT" ? ContractLabel.rightCode(side) ?? (side.isEmpty ? terms?.right ?? "" : side) : side
        strike = (value["strike"] as? Double).flatMap { $0 > 0 && $0.isFinite ? $0 : nil } ?? terms?.strike
        if type == "OPT", suppliedSymbol.isEmpty || ContractLabel.optionName(suppliedSymbol) != nil {
            if let terms, terms.matches(expiration: expiration, strike: strike, right: right) {
                symbol = terms.root
            } else {
                symbol = ""
            }
        } else {
            symbol = suppliedSymbol
        }
    }
    var displayLabel: String { ContractLabel.label(symbol: symbol, expiration: expiration, strike: strike, right: right, raw: label, type: type) }
    var contract: [String: Any] {
        var result: [String: Any] = ["con_id": id, "symbol": symbol, "local_symbol": label,
            "security_type": type, "exchange": exchange, "expiration": expiration, "right": right]
        if let strike { result["strike"] = strike }
        return result
    }
}

@MainActor @Observable
final class ChartInstrumentSearch {
    typealias Read = (String, [URLQueryItem]) async throws -> [String: Any]
    var query = "QQQ"
    var options = false
    var expiration = ""
    var right = "C"
    var strike: Double?
    private(set) var expirations: [String] = []
    private(set) var strikes: [Double] = []
    private(set) var results: [ChartInstrument] = []
    private(set) var busy = false
    private(set) var message: String?
    private var revision = 0
    private var loadedSymbol = ""
    private var currentOption: ChartInstrument?
    var ticker: String { query.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() }
    var canOpen: Bool { !busy && !loadedSymbol.isEmpty && loadedSymbol == ticker && expirations.contains(expiration) && strike.map { strikes.contains($0) } == true }

    func invalidate(clearDates: Bool = true) {
        revision += 1; busy = false; message = nil; results = []; strike = nil; strikes = []
        if clearDates { loadedSymbol = ""; expiration = ""; expirations = [] }
    }
    private func items(_ values: [String: String]) -> [URLQueryItem] {
        values.map { URLQueryItem(name: $0.key, value: $0.value) }
    }
    func search(read: Read) async {
        guard !busy, !ticker.isEmpty else { return }
        invalidate(); let token = revision, name = ticker; busy = true
        defer { if token == revision { busy = false } }
        do {
            let terms = ContractLabel.optionName(name)
            let query = terms.map { ["type": "OPT", "q": $0.root, "expiration": $0.expiration,
                                     "right": $0.right, "strike": String($0.strike)] } ?? ["q": name]
            let response = try await read("api/portfolio/chart-contracts", items(query))
            guard token == revision, name == ticker else { return }
            let found = (response["contracts"] as? [[String: Any]] ?? []).compactMap(ChartInstrument.init)
            if let terms {
                guard found.count == 1, let contract = found.first, contract.type == "OPT",
                      contract.symbol == terms.root, terms.matches(expiration: contract.expiration, strike: contract.strike, right: contract.right) else {
                    message = "Exact option unavailable or ambiguous."; return
                }
            }
            results = found
            if results.isEmpty { message = "No matching contract." }
        } catch { if token == revision { message = connectionMessage(error) } }
    }
    func openPicker(current: ChartInstrument, read: Read) async {
        currentOption = nil
        options = current.type == "OPT"
        query = current.symbol
        guard options else { return }
        var contract = current
        // An adjusted option root (e.g. XYZ1) is not necessarily its stock's ticker.
        if !Self.validUnderlying(ticker) || (ticker.last?.isNumber == true && ContractLabel.optionName(current.label)?.root == ticker) {
            query = ""
            guard let resolved = await resolveFavorite(current, read: read), resolved.type == "OPT",
                  Self.validUnderlying(resolved.symbol) else { return }
            contract = resolved
            query = resolved.symbol
        }
        currentOption = contract
        right = ContractLabel.rightCode(contract.right) ?? "C"
        if loadedSymbol != ticker || expirations.isEmpty { await loadDates(preferred: contract, read: read) }
        else if expirations.contains(contract.expiration) {
            expiration = contract.expiration
            await loadStrikes(preferredStrike: contract.strike, read: read)
        }
    }
    private static func validUnderlying(_ symbol: String) -> Bool {
        symbol.range(of: #"^[A-Z][A-Z0-9.]{0,11}$"#, options: .regularExpression) != nil
    }
    func loadDates(preferred: ChartInstrument? = nil, read: Read) async {
        guard !busy, !ticker.isEmpty else { return }
        invalidate(); let token = revision, name = ticker; busy = true
        defer { if token == revision { busy = false } }
        do {
            let response = try await read("api/portfolio/chart-contracts", items(["type": "OPT_DATES", "q": name]))
            guard token == revision else { return }
            expirations = (response["expirations"] as? [String] ?? []).filter { $0.count == 8 && $0.allSatisfy(\.isNumber) }.sorted()
            loadedSymbol = name
            let selected = preferred.flatMap { $0.symbol == name && $0.right == right && expirations.contains($0.expiration) ? $0 : nil }
            expiration = selected?.expiration ?? expirations.first ?? ""
            if expiration.isEmpty { message = "No available expirations."; return }
            await loadStrikes(preferredStrike: selected?.strike, read: read)
        } catch { if token == revision { message = connectionMessage(error) } }
    }
    func loadStrikes(preferredStrike: Double? = nil, read: Read) async {
        invalidate(clearDates: false)
        guard loadedSymbol == ticker, !expiration.isEmpty else { return }
        let token = revision, name = ticker, date = expiration, side = right; busy = true
        defer { if token == revision { busy = false } }
        do {
            let response = try await read("api/options/strikes", items(["ticker": name, "expiration": date, "optionType": side == "C" ? "CALL" : "PUT"]))
            guard token == revision else { return }
            strikes = Array(Set((response["strikes"] as? [Double] ?? []).filter { $0.isFinite && $0 > 0 })).sorted()
            guard !strikes.isEmpty else { message = "No contracts for this expiration and type."; return }
            if let preferredStrike, strikes.contains(preferredStrike) {
                strike = preferredStrike
                return
            }
            // Strike candidates come from cached chain metadata. A symbol quote
            // is unnecessary to choose one or to qualify the exact contract.
            message = "Choose a strike. IB verifies the exact contract when you open the chart."
        } catch { if token == revision { message = connectionMessage(error) } }
    }
    func resolveFavorite(_ item: ChartInstrument, read: Read) async -> ChartInstrument? {
        revision += 1; let token = revision; busy = true; message = "Finding exact contract…"
        defer { if token == revision { busy = false } }
        do {
            let response = try await read("api/portfolio/chart-contracts", items(["type": "ID", "con_id": String(item.id)]))
            guard token == revision else { return nil }
            let found = (response["contracts"] as? [[String: Any]] ?? []).compactMap(ChartInstrument.init)
            guard found.count == 1, let contract = found.first, contract.id == item.id else {
                message = "Saved contract unavailable. Search for another instrument."; return nil
            }
            message = nil; return contract
        } catch { if token == revision { message = connectionMessage(error) }; return nil }
    }
    func resolve(read: Read) async -> ChartInstrument? {
        guard canOpen, let chosen = strike else { return nil }
        if let currentOption, currentOption.symbol == ticker, currentOption.expiration == expiration,
           currentOption.right == right, currentOption.strike == chosen {
            return await resolveFavorite(currentOption, read: read)
        }
        revision += 1; let token = revision, name = ticker, date = expiration, side = right
        busy = true; message = "Finding exact contract…"
        defer { if token == revision { busy = false } }
        do {
            let response = try await read("api/portfolio/chart-contracts", items(["type": "OPT", "q": name,
                "expiration": date, "right": side, "strike": String(chosen)]))
            guard token == revision else { return nil }
            let found = (response["contracts"] as? [[String: Any]] ?? []).compactMap(ChartInstrument.init)
            guard found.count == 1, let contract = found.first, contract.type == "OPT", contract.symbol == name,
                  contract.expiration == date, contract.right == side, contract.strike == chosen else {
                message = "Exact contract unavailable. Choose another contract."; return nil
            }
            message = nil; return contract
        } catch { if token == revision { message = connectionMessage(error) }; return nil }
    }
}

@MainActor
struct ChartInstrumentPicker: View {
    let current: ChartInstrument?
    let canSelect: Bool
    let onSelect: (ChartInstrument) -> Void
    @Environment(WheelStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var search: ChartInstrumentSearch
    @State private var favorites: ChartFavorites
    @Environment(\.scenePhase) private var phase
    init(current: ChartInstrument?, canSelect: Bool, search: ChartInstrumentSearch? = nil,
         favorites: ChartFavorites? = nil, onSelect: @escaping (ChartInstrument) -> Void) {
        self.current = current; self.canSelect = canSelect; self.onSelect = onSelect
        _search = State(initialValue: search ?? ChartInstrumentSearch()); _favorites = State(initialValue: favorites ?? ChartFavorites())
    }
    private var read: ChartInstrumentSearch.Read { { path, query in try await store.trading.get(path, base: store.address, query: query) } }
    private var context: String { "\(store.address)|\(store.demo)|\(store.trading.accountEpoch ?? "")" }

    private func choose(_ item: ChartInstrument) {
        guard canSelect else { return }
        onSelect(item); dismiss()
    }
    private func row(_ item: ChartInstrument, selectable: Bool = true, saved: Bool = false) -> some View {
        HStack {
            Button {
                if saved { Task { if let resolved = await search.resolveFavorite(item, read: read) { choose(resolved) } } }
                else { choose(item) }
            } label: {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: item.displayLabel).foregroundStyle(.primary)
                    Text([item.type, item.exchange].filter { !$0.isEmpty }.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }.buttonStyle(.plain).disabled(!canSelect || !selectable || search.busy)
            Button { Task { await favorites.toggle(item) } } label: {
                Image(systemName: favorites.items.contains { $0.id == item.id } ? "star.fill" : "star")
                    .foregroundStyle(.yellow).frame(width: 44, height: 44)
            }.buttonStyle(.plain).disabled(!favorites.ready || favorites.busy).accessibilityLabel(favorites.items.contains { $0.id == item.id } ? Text("Remove favorite \(item.displayLabel)") : Text("Favorite \(item.displayLabel)"))
        }
    }
    var body: some View {
        NavigationStack {
            Form {
                if let current { Section("Current instrument") { row(current, selectable: false) } }
                Section {
                    Picker("Instrument type", selection: Binding(get: { search.options }, set: { search.invalidate(); search.options = $0; if $0 { load() } })) {
                        Text("Symbols").tag(false)
                        Text("Options").tag(true)
                    }.pickerStyle(.segmented)
                    HStack {
                        TextField(search.options ? "Underlying" : "Symbol", text: Binding(get: { search.query }, set: { search.invalidate(); search.query = $0 }))
                            .textInputAutocapitalization(.characters).autocorrectionDisabled().submitLabel(.search)
                            .onSubmit { load() }
                        if !search.query.isEmpty {
                            Button { search.invalidate(); search.query = "" } label: { Image(systemName: "xmark.circle.fill") }
                                .buttonStyle(.plain).foregroundStyle(.secondary).accessibilityLabel("Clear symbol")
                        }
                        Button(search.options ? "Load dates" : "Search") { load() }.disabled(search.busy || search.ticker.isEmpty)
                    }
                    if search.options { optionFields }
                    if search.busy { ProgressView("Loading…") }
                    if let message = search.message { NoticeText(message).font(.caption).foregroundStyle(.secondary) }
                    if !canSelect { Text("Wait for the current order request to finish.").font(.caption).foregroundStyle(.orange) }
                }
                if !search.results.isEmpty { Section("Search results") { ForEach(search.results) { row($0) } } }
                Section("Favorites") {
                    if favorites.items.isEmpty { Text("Tap a star to save an instrument across web and iOS.").font(.caption).foregroundStyle(.secondary) }
                    ForEach(favorites.items) { item in
                        row(item, saved: true)
                            .moveDisabled(!favorites.ready || favorites.busy)
                            .accessibilityIdentifier("favorite-\(item.id)")
                    }.onMove { favorites.move(from: $0, to: $1) }
                    if favorites.items.count > 1 { Text("Touch and hold a favorite to reorder.").font(.caption).foregroundStyle(.secondary) }
                    if favorites.busy { ProgressView("Syncing favorites…") }
                    if let message = favorites.message { NoticeText(message).font(.caption).foregroundStyle(.orange) }
                    Button("Refresh favorites") { Task { await favorites.refresh() } }.disabled(favorites.busy)
                }
            }
            .navigationTitle("Select instrument").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }

        .task {
            if let current { await search.openPicker(current: current, read: read) }
        }
        .onDisappear { search.invalidate() }
        .onChange(of: context) { search.invalidate() }
        .task(id: context + "|" + String(phase == .active)) {
            favorites.configure(base: store.address)
            guard phase == .active else { return }
            while !Task.isCancelled {
                await favorites.refresh()
                do { try await Task.sleep(for: .seconds(15)) } catch { return }
            }
        }
    }
    private func load() {
        guard !search.busy, !search.ticker.isEmpty else { return }
        Task { if search.options { await search.loadDates(read: read) } else { await search.search(read: read) } }
    }
    private var optionFields: some View {
        Group {
            Picker("Expiration", selection: Binding(get: { search.expiration }, set: { search.expiration = $0; search.invalidate(clearDates: false); Task { await search.loadStrikes(read: read) } })) {
                Text("Select expiration").tag("")
                ForEach(search.expirations, id: \.self) { date in Text("\(date.prefix(4))-\(date.dropFirst(4).prefix(2))-\(date.suffix(2))").tag(date) }
            }.disabled(search.expirations.isEmpty || search.busy)
            Picker("Type", selection: Binding(get: { search.right }, set: { search.right = $0; search.invalidate(clearDates: false); Task { await search.loadStrikes(read: read) } })) {
                Text("Call").tag("C"); Text("Put").tag("P")
            }.disabled(search.busy)
            Picker("Strike", selection: $search.strike) {
                Text("Select strike").tag(Optional<Double>.none)
                ForEach(search.strikes, id: \.self) { value in Text(value.formatted(.number.precision(.fractionLength(0...4)))).tag(Optional(value)) }
            }.disabled(search.strikes.isEmpty || search.busy)
            Button("Open chart") {
                Task { if let item = await search.resolve(read: read) { choose(item) } }
            }.disabled(!search.canOpen || !canSelect)
        }
    }
}
