import XCTest
@testable import Wheel

@MainActor
final class PhoneChartFeedTests: XCTestCase {
    private let scope = PhoneChartScope(conID: 840227399, interval: 5, session: "all", epoch: "A")
    private let boundary = 1_797_242_400

    private func bar(_ offset: Int, _ close: Double, volume: Int = 0) -> [String: Any] {
        ["time": boundary + offset, "open": close, "high": close, "low": close, "close": close, "volume": volume]
    }

    private func packet(_ seq: Int, _ mode: String, _ bars: [[String: Any]], token: String = "101") -> [String: Any] {
        ["account_epoch": "A", "con_id": scope.conID, "session": "all", "interval": 5, "generation": token,
         "sequence": seq, "server_time": Double(boundary + seq), "mode": mode, "bars": bars]
    }

    func testBoundaryNoFirstTradeCorrectionGapAndDuplicate() throws {
        var stream = PhoneChartStream(scope: scope)
        var delivery = ChartPacketDelivery()
        let old = bar(-300, 26698.75, volume: 901)
        let opening = packet(1, "snapshot", [old])
        let head = try XCTUnwrap(stream.receive(opening))
        XCTAssertEqual(delivery.outgoing(head)["mode"] as? String, "snapshot")
        var quote = packet(2, "delta", [])
        quote["bid"] = 26696.0
        quote["ask"] = 26696.25
        quote["display_last"] = ["price": 26696.25, "ray_only": true]
        let waiting = try XCTUnwrap(stream.receive(quote))
        XCTAssertEqual((waiting["bars"] as? [[String: Any]])?.count, 1)
        XCTAssertEqual((delivery.outgoing(waiting)["bars"] as? [[String: Any]])?.count, 0)
        let first = packet(3, "delta", [bar(0, 26697.25)])
        let printed = try XCTUnwrap(stream.receive(first))
        XCTAssertEqual((printed["bars"] as? [[String: Any]])?.count, 2)
        XCTAssertNil(try stream.receive(first))
        XCTAssertNil(try stream.receive(opening))
        // IB replaces the old and current bucket, including a repeated absolute callback.
        let finalized = bar(-300, 26698.50, volume: 906)
        let current = bar(0, 26696.5, volume: 41)
        let corrected = try XCTUnwrap(stream.receive(packet(4, "delta", [current, finalized, current])))
        let rows = try XCTUnwrap(corrected["bars"] as? [[String: Any]])
        XCTAssertEqual(rows.compactMap { $0["time"] as? Int }, [boundary-300, boundary])
        XCTAssertEqual(rows.compactMap { $0["volume"] as? Int }, [906, 41])
        XCTAssertEqual((corrected["changed_bars"] as? [[String: Any]])?.count, 2)
        XCTAssertEqual(delivery.outgoing(corrected)["mode"] as? String, "snapshot")
        XCTAssertTrue(delivery.outgoing(printed).isEmpty)
        let gap = try XCTUnwrap(stream.receive(packet(5, "delta", [bar(600, 26700)])))
        XCTAssertEqual((gap["bars"] as? [[String: Any]])?.count, 3, "No synthetic bar at +300")
        let filled = try XCTUnwrap(stream.receive(packet(6, "delta", [bar(300, 26699.25)])))
        XCTAssertEqual((filled["bars"] as? [[String: Any]])?.compactMap { $0["close"] as? Double },
                       [26698.50, 26696.5, 26699.25, 26700])
    }

    func testFreshSnapshotOnReconnectAndScopeIsolation() throws {
        let start = packet(1, "snapshot", [bar(0, 26698)])
        var stream = PhoneChartStream(scope: scope)
        let first = try XCTUnwrap(stream.receive(start))
        for (key, value) in ["account_epoch": "B", "con_id": 840227391, "interval": 1, "session": "rth"] as [String: Any] {
            var wrong = start
            wrong[key] = value
            XCTAssertFalse(scope.accepts(wrong, after: first))
            XCTAssertThrowsError(try stream.receive(wrong))
        }
        XCTAssertThrowsError(try stream.receive(packet(3, "delta", [])))
        XCTAssertThrowsError(try stream.receive(packet(2, "delta", [], token: "102")))
        let latest = try XCTUnwrap(stream.receive(packet(9, "snapshot", [bar(300, 26701)], token: "102")))
        XCTAssertThrowsError(try stream.receive(packet(10, "snapshot", [bar(300, 26701)], token: "101")))
        XCTAssertFalse(scope.accepts(packet(10, "snapshot", [bar(0, 26698)], token: "102"), after: latest))
        XCTAssertFalse(scope.accepts(packet(10, "snapshot", [bar(300, 26698)], token: "101"), after: latest))
        XCTAssertFalse(scope.accepts(packet(2, "snapshot", [bar(300, 26698)], token: "102"), after: latest))
        var reconnect = PhoneChartStream(scope: scope)
        var snapshot = packet(1, "snapshot", [bar(300, 26703)], token: "103")
        snapshot["server_time"] = Double(boundary+10)
        let fresh = try XCTUnwrap(reconnect.receive(snapshot))
        XCTAssertTrue(scope.accepts(fresh, after: latest))
        XCTAssertNotEqual(first["stream_id"] as? String, fresh["stream_id"] as? String)
    }

    func testInitialProtectionTemplatesOnlyMigrateOnce() {
        var options = ["FUTsl": "off", "FUTbracket": "off", "OPTmode": "price", "OPTslMode": "percent"]
        XCTAssertTrue(PhoneOrderTemplate.migrate("FUT", tp: "2.00", sl: "1.0", options: &options))
        XCTAssertEqual(PhoneOrderTemplate.amount, "300")
        XCTAssertEqual(options["FUTmode"], "profit")
        XCTAssertEqual(options["FUTslMode"], "profit")
        XCTAssertEqual(options["FUTsl"], "off")
        XCTAssertEqual(options["FUTbracket"], "off")
        options["FUTmode"] = "distance"
        options["FUTslMode"] = "distance"
        XCTAssertFalse(PhoneOrderTemplate.migrate("FUT", tp: "2", sl: "1", options: &options))
        XCTAssertFalse(PhoneOrderTemplate.migrate("OPT", tp: "0.2", sl: "0.1", options: &options))
        XCTAssertFalse(PhoneOrderTemplate.migrate("STK", tp: "3", sl: "0.1", options: &options))
        XCTAssertEqual(options["OPTmode"], "price")
        XCTAssertEqual(options["OPTslMode"], "percent")
        XCTAssertNil(options["STKmode"])
    }

    func testDraftSizeResetsByAccountContractAndGroupAndIgnoresOldCapacity() {
        var size = PhoneOrderQuantity()
        var packet: [String: Any] = ["con_id": 7, "account_epoch": "A", "security_type": "OPT",
                                     "option_right": "C", "covered_call_capacity": 12]
        func read(_ scope: String, _ state: [String: Any] = [:], current: Bool = true, type: String = "OPT") -> String {
            size.text(scope: scope, type: type, state: state, packet: packet, conID: 7, epoch: "A", isCurrent: current)
        }
        XCTAssertEqual(read("A|7|g"), "10")
        XCTAssertEqual(read("A|7|g", current: false), "0")
        packet["covered_call_capacity"] = 4
        XCTAssertEqual(read("A|7|g"), "4")
        size.edit("3", for: "A|7|g")
        packet["covered_call_capacity"] = 1
        XCTAssertEqual(read("A|7|g"), "3")
        XCTAssertEqual(read("A|7|g", ["live_initial_scope": true]), "1")
        XCTAssertEqual(read("A|7|next"), "1")
        XCTAssertEqual(read("A|8|g", type: "FUT"), "1")
        packet["account_epoch"] = "B"
        XCTAssertEqual(read("B|7|g"), "0")
        packet["account_epoch"] = "A"; packet["con_id"] = 8
        XCTAssertEqual(read("A|8|g"), "0")
        packet["con_id"] = 7; packet["option_right"] = "P"
        XCTAssertEqual(read("A|7|next"), "1")
        let entries: [[String: Any]] = [["role": "entry_1", "quantity": 2.0], ["role": "entry_2", "quantity": 1.0],
                                         ["role": "sl", "quantity": 3.0], ["role": "tp", "quantity": 3.0]]
        XCTAssertEqual(read("A|7|next", ["active": true, "orders": entries]), "3")
        XCTAssertEqual(read("A|7|next", ["active": true, "orders": entries, "position": -1.0]), "1")
    }

    func testJoinRequiresOriginalIdentityAndTerms() {
        func review(_ stream: String, group: String = "g", tif: String = "DAY") -> PhoneJoinReview {
            PhoneJoinReview(context: "live", group: group, generation: "12", stream: stream,
                            side: 1, price: 7000, quantity: 3, tif: tif, protection: "on", tp: "300", sl: "300", initialScope: false)
        }
        let tap = review("a")
        XCTAssertNotEqual(tap, review("b"))
        XCTAssertNotEqual(tap, review("a", group: "next"))
        XCTAssertNotEqual(tap, review("a", tif: "GTC"))
        var body: [String: Any] = ["con_id": 7, "entry_type": "LMT", "side": 1, "entry": 7000.0, "quantity": 3.0]
        XCTAssertTrue(tap.matches(body, conID: 7, quote: 7000))
        XCTAssertFalse(tap.matches(body, conID: 8, quote: 7000))
        XCTAssertFalse(tap.matches(body, conID: 7, quote: nil))
        XCTAssertFalse(tap.matches(body, conID: 7, quote: 7000.25))
        body["quantity"] = 1.0
        XCTAssertFalse(tap.matches(body, conID: 7, quote: 7000))
    }
}
