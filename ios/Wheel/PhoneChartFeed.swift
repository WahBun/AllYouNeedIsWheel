import Foundation

// A candle is identified by the server's instrument, session and interval.
// Neither a quote nor the time at which the phone wakes can start a bar.
struct PhoneChartScope {
    let conID: Int
    let interval: Int
    let session: String
    let epoch: String?

    func matches(_ packet: [String: Any]) -> Bool {
        packet["con_id"] as? Int == conID &&
        packet["interval"] as? Int == interval &&
        packet["session"] as? String == session &&
        packet["account_epoch"] as? String == epoch
    }

    // A reconnect can start a new local sequence at 1. Compare the server's
    // generation (nanoseconds encoded as text), not the old socket's sequence.
    func accepts(_ packet: [String: Any], after previous: [String: Any]) -> Bool {
        guard matches(packet) else { return false }
        guard matches(previous) else { return true }
        if let old = previous["generation"] as? String, let new = packet["generation"] as? String,
           let before = UInt64(old), let now = UInt64(new), now < before { return false }
        if let old = previous["server_time"] as? NSNumber,
           let now = packet["server_time"] as? NSNumber, now.doubleValue < old.doubleValue { return false }
        // The finite recovery snapshot can lag the last pushed candle. Wait
        // for the server to catch up instead of drawing the previous bucket.
        if let last = (previous["bars"] as? [[String: Any]])?.last?["time"] as? NSNumber {
            guard let next = (packet["bars"] as? [[String: Any]])?.last?["time"] as? NSNumber, next.doubleValue >= last.doubleValue else { return false }
        }
        return true
    }
}

struct PhoneChartStream {
    let scope: PhoneChartScope
    private let streamID = UUID().uuidString
    private var sequence = 0
    private var generation: String?
    private var bars: [Int: [String: Any]] = [:]
    private var orderedTimes: [Int] = []
    private var orderedBars: [[String: Any]] = []
    private var lastServerTime: Double?

    init(scope: PhoneChartScope) { self.scope = scope }

    mutating func receive(_ incoming: [String: Any]) throws -> [String: Any]? {
        guard scope.matches(incoming),
              let next = incoming["sequence"] as? Int, next > 0,
              let token = incoming["generation"] as? String, !token.isEmpty,
              let updates = incoming["bars"] as? [[String: Any]] else {
            throw AppError.message("Chart stream resynchronizing")
        }
        guard next > sequence else { return nil }
        let timestamp = (incoming["server_time"] as? NSNumber)?.doubleValue
        if let timestamp, let lastServerTime, timestamp < lastServerTime {
            throw AppError.message("Chart stream resynchronizing")
        }
        let snapshot = incoming["mode"] as? String == "snapshot"
        if snapshot {
            // The server can replace a full queue with a new snapshot.
            if let generation, let old = UInt64(generation), let new = UInt64(token), new < old {
                throw AppError.message("Chart stream resynchronizing")
            }
            bars.removeAll(keepingCapacity: true)
            orderedTimes.removeAll(keepingCapacity: true)
            generation = token
        } else if incoming["mode"] as? String != "delta" || sequence == 0 || next != sequence + 1 || generation != token {
            throw AppError.message("Chart stream resynchronizing")
        }
        var reorder = false
        var changed = Set<Int>()
        for bar in updates {
            guard let stamp = bar["time"] as? Int else { throw AppError.message("Chart stream resynchronizing") }
            if bars[stamp] == nil {
                if let last = orderedTimes.last, stamp < last { reorder = true }
                orderedTimes.append(stamp)
            }
            // These are absolute IB bars. A correction replaces, never adds.
            bars[stamp] = bar
            if !snapshot { changed.insert(stamp) }
        }
        if reorder { orderedTimes.sort() }
        if snapshot || !updates.isEmpty {
            orderedBars = orderedTimes.compactMap { bars[$0] }
        }
        sequence = next
        lastServerTime = timestamp ?? lastServerTime
        var packet = incoming
        packet["stream_id"] = streamID
        packet["bars"] = orderedBars
        if !snapshot { packet["changed_bars"] = changed.sorted().compactMap { bars[$0] } }
        return packet
    }
}
