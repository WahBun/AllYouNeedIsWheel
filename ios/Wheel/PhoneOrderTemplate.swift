import Foundation

enum PhoneOrderTemplate {
    // Match the desktop's one-time migration. Preserve enable switches, custom
    // prices, percentages and deliberately reselected distances on later runs.
    static func migrate(_ type: String, tp: String, sl: String, options: inout [String: String]) -> Bool {
        let key = type + "amountDefaultV1"
        guard options[key] == nil else { return false }
        options[key] = "1"
        guard (options[type + "mode"] ?? "distance") == "distance",
              (options[type + "slMode"] ?? "distance") == "distance",
              Double(tp) == (type == "FUT" ? 2 : 0.2),
              Double(sl) == (type == "FUT" ? 1 : 0.1) else { return false }
        options[type + "mode"] = "profit"
        options[type + "slMode"] = "profit"
        return true
    }

    static let amount = "300"
}

// A draft belongs to one account, contract and order group. A working
// broker entry and a filled position are never defaults for the next draft.
struct PhoneOrderQuantity {
    private var owner: String?
    private var manual: String?

    mutating func edit(_ value: String, for scope: String) {
        owner = scope
        manual = value
    }

    func text(scope: String, type: String, state: [String: Any], packet: [String: Any],
              conID: Int?, epoch: String?, isCurrent: Bool) -> String {
        if state["active"] as? Bool == true {
            if let position = state["position"] as? Double, position.isFinite, position != 0 {
                return String(format: "%g", abs(position))
            }
            let entries = (state["orders"] as? [[String: Any]] ?? []).filter {
                guard let role = $0["role"] as? String else { return false }
                return role == "entry" || role.hasPrefix("entry_")
            }
            let size = entries.reduce(0.0) { $0 + ($1["quantity"] as? Double ?? 0) }
            if size.isFinite, size > 0 { return String(format: "%g", size) }
            if let total = state["quantity"] as? Double, total.isFinite, total > 0 {
                return String(format: "%g", total)
            }
        }
        if state["live_initial_scope"] as? Bool == true { return "1" }
        if scope == owner, let manual { return manual }
        guard type == "OPT" else { return "1" }
        guard isCurrent, let conID, packet["con_id"] as? Int == conID,
              packet["account_epoch"] as? String == epoch, packet["security_type"] as? String == "OPT",
              let right = packet["option_right"] as? String else { return "0" }
        if right == "P" { return "1" }
        guard right == "C", let capacity = packet["covered_call_capacity"] as? Int else { return "0" }
        return String(min(TradeRules.chartQuantityLimit(securityType: type, state: state), max(0, capacity)))
    }
}

// The tap and the message back from WebKit can straddle an account switch,
// reconnect or ticket edit. A Join may submit only the terms the user saw.
struct PhoneJoinReview: Equatable {
    let context: String
    let group: String
    let generation: String?
    let stream: String?
    let side: Int
    let price: Double
    let quantity: Double
    let tif: String
    let protection: String
    let tp: String
    let sl: String
    let initialScope: Bool

    func matches(_ body: [String: Any], conID: Int?, quote: Double?) -> Bool {
        guard let conID, conID > 0, body["con_id"] as? Int == conID, side == 1 || side == -1,
              price.isFinite, price > 0, price == quote else { return false }
        return body["entry_type"] as? String == "LMT" && body["side"] as? Int == side &&
            body["entry"] as? Double == price && body["quantity"] as? Double == quantity
    }
}
