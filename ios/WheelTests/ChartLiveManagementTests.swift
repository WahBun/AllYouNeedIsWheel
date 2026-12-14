import XCTest
@testable import Wheel

final class ChartLiveManagementTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1000)
    private var packet: [String: Any] { ["con_id": 7, "account_epoch": "test", "server_time": 1000.0, "quote_expires_at": 1003.0, "bid": 2.1, "ask": 2.2, "price_rules": [["low": 0.0, "increment": 0.01]]] }
    private func state(_ position: Double = -4) -> [String: Any] { ["live_options_scope": true, "position": position, "order_ref": "owned"] }
    private func request(_ action: String, position: Double = -4, fields: [String: Any] = [:], quote: [String: Any]? = nil, received: Date? = nil) throws -> [String: Any] {
        try TradeRules.liveChartManagementRequest(["action": action, "quantity": 1, "expected_ref": "owned"].merging(fields) { _, new in new }, state: state(position), packet: quote ?? packet, conID: 7, epoch: "test", received: received ?? now, now: now)
    }
    func testFractionalStockHoldingAddPreservesExactPositionAndWholeOrderQuantity() throws {
        let body = try request("add", position: 302.1533, quote: packet.merging(["security_type": "STK"]) { _, n in n })
        XCTAssertEqual(body["expected_position"] as? Double, 302.1533)
        XCTAssertEqual(body["quantity"] as? Int, 1)
        XCTAssertEqual(body["side"] as? Int, 1)
        XCTAssertEqual(body["entry_type"] as? String, "LMT")
        XCTAssertEqual(body["entry"] as? Double, 2.15)
    }

    func testNewScopeQuantityLimitsAndLegacyCompatibility() {
        for type in ["OPT", "FUT", "STK"] {
            XCTAssertEqual(TradeRules.chartQuantityLimit(securityType: type, state: state()), type == "STK" ? 1000 : 10)
            XCTAssertEqual(TradeRules.chartQuantityLimit(securityType: type, state: ["live_initial_scope": true]), 1)
        }
    }

    func testOptionsAndStocksUseMidpointForUnpricedActionsIncludingPaper() throws {
        for kind in ["OPT", "STK"] { for position in [-4.0, 4.0] { for action in ["add", "trim", "close"] {
            let priceKey = action == "add" ? "entry" : "exit_price"
            let typeKey = action == "add" ? "entry_type" : "exit_type"
            let q = packet.merging(["security_type": kind, "bid": 2.10, "ask": 2.21]) { _, n in n }
            let body = try request(action, position: position, quote: q)
            let buy = action == "add" ? position > 0 : position < 0
            XCTAssertEqual(body[priceKey] as? Double, buy ? 2.15 : 2.16)
            XCTAssertEqual(body[typeKey] as? String, "LMT")
            let paper = try TradeRules.liveChartManagementRequest(["action": action, "expected_ref": "owned"], state: ["position": position, "order_ref": "owned"], packet: q, conID: 7, epoch: "test", received: now, now: now)
            XCTAssertEqual(paper[priceKey] as? Double, buy ? 2.15 : 2.16)
        } } }
    }

    func testMidpointNeverUsesCachedDisplayQuoteOrBypassesFreshness() throws {
        for changes in [["bid": NSNull()], ["ask": Double.nan], ["quote_expires_at": 999.0], ["price_rules": []], ["account_epoch": "other"]] as [[String: Any]] {
            let q = packet.merging(["security_type": "OPT", "option_display_quote": ["bid": 2.1, "ask": 2.2]]) { _, n in n }.merging(changes) { _, n in n }
            XCTAssertThrowsError(try request("close", quote: q))
        }
    }

    func testCrossedStopCloseUsesFreshMidpointAndOriginalPositionGuard() throws {
        let q = packet.merging(["security_type": "OPT", "bid": 0.51, "ask": 0.53]) { _, n in n }
        let fields: [String: Any] = ["source": "sl-drag-mid", "expected_position": -2.0, "chart_confirmed": true]
        let body = try request("close", position: -2, fields: fields, quote: q)
        XCTAssertEqual(body["exit_price"] as? Double, 0.52)
        XCTAssertEqual(body["exit_type"] as? String, "LMT")
        XCTAssertThrowsError(try request("close", position: -1, fields: fields, quote: q))
        XCTAssertThrowsError(try request("close", position: -2, fields: fields, quote: q, received: now.addingTimeInterval(-4)))
    }

    func testChosenOptionAndStockPricesAreNeverReplacedByMidpoint() throws {
        for kind in ["OPT", "STK"] { for position in [-2.0, 2.0] { for action in ["add", "trim", "close"] {
            let priceKey = action == "add" ? "entry" : "exit_price"
            let typeKey = action == "add" ? "entry_type" : "exit_type"
            let q = packet.merging(["security_type": kind, "bid": 0.51, "ask": 0.53]) { _, n in n }
            for orderType in action == "add" ? ["LMT", "STP"] : ["LMT"] {
                let body = try request(action, position: position, fields: [typeKey: orderType, priceKey: 0.46], quote: q)
                XCTAssertEqual(body[priceKey] as? Double, 0.46)
                XCTAssertEqual(body[typeKey] as? String, orderType)
            }
            XCTAssertThrowsError(try request(action, fields: [typeKey: "LMT"], quote: q))
            XCTAssertThrowsError(try request(action, fields: [typeKey: "LMT", priceKey: Double.nan], quote: q))
            XCTAssertThrowsError(try request(action, fields: [typeKey: "MKT", priceKey: 0.46], quote: q))
            XCTAssertThrowsError(try request(action, fields: [typeKey: "LMT", priceKey: 0.46, "expected_position": 99.0], quote: q))
        } } }
    }

    func testStockAndFutureScopeIncludesProtectionSnapshotForQuoteAdd() throws {
        for kind in ["STK", "FUT"] {
            let state: [String: Any] = ["live_chart_scope": true, "position": 3.0, "order_ref": "owned", "tp": 3.0, "sl": 1.0]
            let body = try TradeRules.liveChartManagementRequest(["action": "add", "quantity": 1, "expected_ref": "owned"], state: state, packet: packet.merging(["security_type": kind]) { _, new in new }, conID: 7, epoch: "test", received: now, now: now)
            XCTAssertEqual(body["entry_type"] as? String, "LMT")
            XCTAssertEqual(body["side"] as? Int, 1)
            XCTAssertEqual(body["expected_tp"] as? Double, 3)
            XCTAssertEqual(body["expected_sl"] as? Double, 1)
        }
    }
    func testLiveLongAndShortActionsUseCorrectFreshQuoteLimits() throws {
        for position in [-4.0, 4.0] {
            for action in ["add", "trim", "close"] {
                let body = try request(action, position: position)
                XCTAssertEqual(body[action == "add" ? "entry_type" : "exit_type"] as? String, "LMT")
                let ask = action == "add" ? position > 0 : position < 0
                XCTAssertEqual(body[action == "add" ? "entry" : "exit_price"] as? Double, ask ? 2.2 : 2.1)
                XCTAssertEqual(body["expected_position"] as? Double, position)
                XCTAssertEqual(body["expected_ref"] as? String, "owned")
            }
        }
    }
    func testStaleWrongAccountWrongContractAndCrossedQuotesReject() {
        for changes in [["quote_expires_at": 999.0], ["account_epoch": "other"], ["con_id": 8], ["bid": 2.3], ["ask": Double.nan]] as [[String: Any]] {
            XCTAssertThrowsError(try request("close", quote: packet.merging(changes) { _, new in new }))
        }
        XCTAssertThrowsError(try request("add", received: now.addingTimeInterval(-4)))
    }
    func testTerminalOptionClosePricesAndJoinMatchReviewedBook() throws {
        for (position, expected) in [(2.0, 2.15), (-2.0, 2.15)] {
            let q = packet.merging(["security_type": "OPT"]) { _, n in n }
            let request = try TradeRules.liveChartManagementRequest(["action": "close", "expected_ref": "owned"],
                state: state(position), packet: q, conID: 7, epoch: "test", received: now, now: now, terminalChart: true)
            XCTAssertEqual(request["exit_price"] as? Double, expected)
        }
        XCTAssertEqual(TradeRules.joinQuote("bid", packet: packet, conID: 7, epoch: "test", received: now, now: now), 2.1)
        for change in [["bid": 3.0], ["ask": NSNull()], ["account_epoch": "other"], ["con_id": 8], ["quote_expires_at": 999.0]] as [[String: Any]] {
            XCTAssertNil(TradeRules.joinQuote("ask", packet: packet.merging(change) { _, n in n }, conID: 7, epoch: "test", received: now, now: now))
        }
    }
    private func terminalRequest(_ action: String, _ size: Double, changes: [String: Any] = [:],
                                 quote: [String: Any] = [:], fields: [String: Any] = [:]) throws -> [String: Any] {
        let snapshot = [["position": size, "entry": 2.123]]
        var current = state(size)
        current.merge(["entry": 2.123, "edit_snapshot": snapshot, "be_allowed": true]) { _, n in n }
        current.merge(changes) { _, n in n }
        var book = packet
        book["security_type"] = "OPT"
        book.merge(quote) { _, n in n }
        var intent: [String: Any] = action == "close" ? TradeRules.chartCloseRequest(current) :
            ["action": action, "expected_ref": "owned", "expected_snapshot": snapshot]
        intent.merge(fields) { _, n in n }
        return try TradeRules.liveChartManagementRequest(intent, state: current, packet: book,
            conID: 7, epoch: "test", received: now, now: now, terminalChart: true)
    }

    func testOptionMidRoundsToReviewedTickWithoutChangingFuturesOrManualLimits() throws {
        for size in [2.0, -2.0] {
            let mid = try terminalRequest("close", size, quote: ["bid": 178.33, "ask": 179.0])
            XCTAssertEqual(mid["exit_price"] as? Double, size > 0 ? 178.67 : 178.66)
            XCTAssertEqual(mid["exit_type"] as? String, "LMT")
            XCTAssertEqual(mid["expected_position"] as? Double, size)
            let grid: [[String: Double]] = [["low": 0, "increment": 0.01], ["low": 3, "increment": 0.05]]
            let stepped = try terminalRequest("close", size, quote: ["bid": 3.10, "ask": 3.15, "price_rules": grid])
            XCTAssertEqual(stepped["exit_price"] as? Double, size > 0 ? 3.15 : 3.10)
            let future = try terminalRequest("close", size, quote: ["security_type": "FUT"])
            XCTAssertEqual(future["exit_price"] as? Double, size > 0 ? 2.1 : 2.2)
            let manual = try terminalRequest("close", size, fields: ["exit_type": "LMT", "exit_price": 1.98])
            XCTAssertEqual(manual["exit_price"] as? Double, 1.98)
        }
    }

    func testOptionCloseAndNewStopRequireCurrentTwoSidedBook() {
        for quote in [["bid": NSNull()], ["ask": 2.301], ["bid": 2.4], ["price_rules": []],
                      ["quote_expires_at": 999.0], ["account_epoch": "other"], ["con_id": 8]] as [[String: Any]] {
            for action in ["close", "be"] {
                XCTAssertThrowsError(try terminalRequest(action, 1, quote: ["bid": 2.15].merging(quote) { _, n in n }))
            }
        }
    }

    func testUnprotectedOptionBreakEvenUsesPositionBasisAndExecutableSide() throws {
        for size in [2.0, -2.0] {
            let target = size > 0 ? 2.14 : 2.11
            let quote = size > 0 ? ["bid": 2.15] : ["bid": 2.05, "ask": 2.10]
            let stop = try terminalRequest("be", size, quote: quote)
            XCTAssertEqual(stop["reviewed_be_price"] as? Double, target)
            XCTAssertEqual(stop["manual_stop_quantity"] as? Bool, true)
            XCTAssertEqual(stop["expected_position"] as? Double, size)
            XCTAssertEqual(stop["expected_ref"] as? String, "owned")
            XCTAssertNil(stop["exit_price"])
            let confirm = ["reviewed_be_price": target, "expected_position": size]
            _ = try terminalRequest("be", size, quote: quote, fields: confirm)
            XCTAssertThrowsError(try terminalRequest("be", size, quote: [size > 0 ? "bid" : "ask": target], fields: confirm))
            XCTAssertThrowsError(try terminalRequest("be", size, changes: ["entry": 2.11], quote: quote, fields: confirm))
            XCTAssertThrowsError(try terminalRequest("be", -size, quote: quote, fields: confirm))
        }
    }

    func testOptionBreakEvenRejectsConflictsAndPreservesWorkingStopPath() throws {
        let quote = ["bid": 2.15]
        for changes in [["be_allowed": false], ["tp": 3.0], ["closing": true], ["edit_snapshot": []],
                        ["orders": [["role": "trim_1", "status": "PendingCancel"]]],
                        ["orders": [["role": "sl", "status": "Submitted"]]]] as [[String: Any]] {
            XCTAssertThrowsError(try terminalRequest("be", 1, changes: changes, quote: quote))
        }
        for fields in [["expected_ref": "other"], ["expected_snapshot": []], ["reviewed_be_price": 2.15]] as [[String: Any]] {
            XCTAssertThrowsError(try terminalRequest("be", 1, quote: quote, fields: fields))
        }
        let closed: [[String: Any]] = [["role": "tp_1", "status": "Filled"], ["role": "sl", "status": "Cancelled"]]
        _ = try terminalRequest("be", 1, changes: ["orders": closed], quote: quote)
        let existing = try terminalRequest("be", 1, changes: ["sl": 1.95], quote: ["quote_expires_at": 999.0])
        XCTAssertNil(existing["reviewed_be_price"])
        XCTAssertEqual(existing["expected_ref"] as? String, "owned")
    }

    func testReviewedBreakEvenMatchesContractTickInEitherDirection() {
        let rules: [[String: Any]] = [["low": 0.0, "increment": 0.25]]
        XCTAssertEqual(ChartProtectionMath.breakEven(entry: 10.10, position: 2, rules: rules), 10.50)
        XCTAssertEqual(ChartProtectionMath.breakEven(entry: 10.10, position: -2, rules: rules), 9.75)
        XCTAssertNil(ChartProtectionMath.breakEven(entry: 10, position: 0, rules: rules))
    }
    func testChangedPositionIdentityCannotBeOverwritten() {
        for fields in [["expected_ref": "foreign"], ["expected_position": -3.0], ["con_id": 8]] as [[String: Any]] {
            XCTAssertThrowsError(try request("close", fields: fields))
        }
    }
    func testChosenLimitCloseAndStopAddKeepExactUserPrice() throws {
        let close = try request("close", fields: ["exit_type": "LMT", "exit_price": 1.75])
        XCTAssertEqual(close["exit_price"] as? Double, 1.75)
        let add = try request("add", fields: ["entry_type": "STP", "entry": 2.5])
        XCTAssertEqual(add["entry"] as? Double, 2.5)
        XCTAssertEqual(add["entry_type"] as? String, "STP")
        XCTAssertThrowsError(try request("close", fields: ["exit_type": "MKT", "exit_price": 1.75]))
        XCTAssertThrowsError(try request("close", fields: ["exit_type": "LMT", "exit_price": "bad"]))
        XCTAssertThrowsError(try request("add", fields: ["entry_type": "STP"]))
    }
    func testPaperProtectedGroupAndOtherActionsRemainUnchanged() throws {
        let incoming: [String: Any] = ["action": "close", "expected_ref": "paper"]
        let result = try TradeRules.liveChartManagementRequest(incoming, state: ["position": 3.0, "scalable": true], packet: [:], conID: 7, epoch: nil, received: nil)
        XCTAssertNil(result["exit_type"])
        XCTAssertEqual(result["expected_ref"] as? String, "paper")
        let pending = TradeRules.chartCloseRequest(["position": 0.0, "entry_editable": true, "order_ref": "owned", "edit_snapshot": []])
        let unchanged = try TradeRules.liveChartManagementRequest(pending, state: state(0), packet: [:], conID: 7, epoch: nil, received: nil)
        XCTAssertEqual(unchanged["action"] as? String, "edit_entry")
        XCTAssertEqual(unchanged["cancel"] as? Bool, true)
    }
}

extension ChartLiveManagementTests {
    func testProfitAmountUsesWholePositionAndTickRounding() {
        XCTAssertNil(ChartProtectionMath.multiplier(packet: ["security_type": "OPT"]))
        XCTAssertNil(ChartProtectionMath.multiplier(packet: ["security_type": "FUT", "multiplier": 0.0]))
        XCTAssertEqual(ChartProtectionMath.multiplier(packet: ["security_type": "STK"]), 1)
        XCTAssertEqual(ChartProtectionMath.multiplier(packet: ["security_type": "OPT", "multiplier": 100.0]), 100)
        let rules: [[String: Any]] = [["low": 0.0, "increment": 0.25]]
        XCTAssertEqual(ChartProtectionMath.target(entry: 100, side: 1, value: 300, mode: "profit", quantity: 3, multiplier: 2, rules: rules), 150)
        XCTAssertEqual(ChartProtectionMath.target(entry: 100, side: -1, value: 300, mode: "profit", quantity: 3, multiplier: 2, rules: rules), 50)
        XCTAssertEqual(ChartProtectionMath.target(entry: 100, side: 1, value: 300, mode: "profit", quantity: 4, multiplier: 2, rules: rules), 137.5)
        XCTAssertEqual(ChartProtectionMath.target(entry: 100, side: 1, value: 302, mode: "profit", quantity: 3, multiplier: 2, rules: rules), 150.25)
        XCTAssertEqual(ChartProtectionMath.target(entry: 10, side: -1, value: 300, mode: "profit", quantity: 3, multiplier: 100, rules: rules), 9)
        for (quantity, multiplier, amount) in [(0.0, 2.0, 300.0), (3, 0, 300), (3, 2, 0.001), (3, 2, Double.nan)] {
            XCTAssertNil(ChartProtectionMath.target(entry: 100, side: 1, value: amount, mode: "profit", quantity: quantity, multiplier: multiplier, rules: rules))
        }
        XCTAssertNil(ChartProtectionMath.target(entry: 1, side: -1, value: 300, mode: "profit", quantity: 1, multiplier: 100, rules: rules))
    }
}
