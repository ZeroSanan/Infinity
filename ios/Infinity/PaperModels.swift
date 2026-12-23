import Foundation

enum TradeSide: String, Decodable {
    case LONG, SHORT
    var title: String { self == .LONG ? "Long" : "Short" }
}

struct PaperTrade: Decodable, Identifiable {
    struct Live: Decodable {
        var price: Double?
        var r: Double?
        var pnlUsd: Double?
    }
    struct Snapshot: Decodable {
        var scenarioStatus: String?
        var dailyState: String?
        var h4State: String?
    }
    var id: Int
    var symbol: String
    var market: String
    var side: TradeSide
    var status: String
    var entry: Double?
    var limitPrice: Double?
    var stop: Double
    var initialStop: Double?
    var tp: Double
    var riskUsd: Double?
    var positionUsd: Double?
    var leverage: Double?
    var createdMs: Double?
    var closedMs: Double?
    var exitPrice: Double?
    var exitReason: String?
    var rMultiple: Double?
    var pnlUsd: Double?
    var ambiguous: Bool?
    var warnings: [String]?
    var note: String?
    var snapshot: Snapshot?
    var live: Live?

    var ticker: String { symbol.hasSuffix("USDT") ? String(symbol.dropLast(4)) : symbol }
    var isActive: Bool { status == "open" || status == "pending" }
    var start: Double? { entry ?? limitPrice }

    /// Dollars made or lost if the trade ends at `exit`, after the 0.05 % fee on each side
    /// (the same sum as core/paper.py).
    func pnl(at exit: Double) -> Double? {
        guard let e = start, e > 0, let size = positionUsd else { return nil }
        let qty = size / e, s: Double = side == .LONG ? 1 : -1
        return qty * s * (exit - e) - (size + qty * exit) * 0.0005
    }
    var pnlAtStop: Double? { pnl(at: stop) }
    var pnlAtTarget: Double? { pnl(at: tp) }
    var outcome: String {
        switch status {
        case "open": return "Open"
        case "pending": return "Waiting to fill"
        case "cancelled": return "Cancelled"
        case "expired": return "Expired unfilled"
        default:
            switch exitReason {
            case "tp": return "Hit target"
            case "sl": return "Hit stop"
            case "manual": return "Closed by you"
            default: return "Closed"
            }
        }
    }
}

struct PaperSummary: Decodable {
    var n: Int
    var winRate: Double?
    var totalR: Double?
    var avgR: Double?
    var totalPnl: Double?
}

struct PaperStats: Decodable {
    var n: Int
    var winRate: Double?
    var totalR: Double?
    var avgR: Double?
    var totalPnl: Double?
    var profitFactor: Double?
    var equity: Double?
    var maxDrawdownPct: Double?
    var curve: [[Double]]?
    var openPnlUsd: Double?
    var startEquity: Double
    var currentRun: Int
    var runs: [Int]
    var byStatus: [String: PaperSummary]?
    var bySymbol: [String: PaperSummary]?
    var bySide: [String: PaperSummary]?
    var byRules: [String: PaperSummary]?
}

struct PaperPreview: Decodable {
    var ok: Bool
    var error: String?
    var price: Double?
    var fillsNow: Bool?
    var stopPct: Double?
    var tpPct: Double?
    var rr: Double?
    var positionUsd: Double?
    var leverage: Double?
    var pnlAtStop: Double?
    var pnlAtTp: Double?
    var warnings: [String]?
}

extension API {
    private struct Trades: Decodable {
        var ok: Bool
        var error: String?
        var trades: [PaperTrade]?
    }
    private struct Done: Decodable {
        var ok: Bool
        var error: String?
    }

    static func paperTrades(_ query: [String: String] = [:]) async throws -> [PaperTrade] {
        let r: Trades = try await get("/api/paper/trades", query)
        if !r.ok { throw APIError.message(r.error ?? "Paper trades are unavailable right now.") }
        return r.trades ?? []
    }

    static func paperStats(run: String) async throws -> PaperStats { try await get("/api/paper/stats", ["run": run]) }

    static func paperPreview(_ order: [String: Any]) async throws -> PaperPreview {
        try decode(try await raw("/api/paper/preview", method: "POST", body: order))
    }

    static func paperPlace(_ order: [String: Any]) async throws { try await paperPost("/api/paper/orders", order) }

    static func paperAction(_ id: Int, _ action: String, _ body: [String: Any] = [:]) async throws {
        try await paperPost("/api/paper/trades/\(id)/\(action)", body)
    }

    private static func paperPost(_ path: String, _ body: [String: Any]) async throws {
        let r: Done = try decode(try await raw(path, method: "POST", body: body))
        if !r.ok { throw APIError.message(r.error ?? "That didn't go through.") }
    }
}

extension Fmt {
    static func sentence(_ s: String) -> String { String(s.prefix(1)).uppercased() + String(s.dropFirst()) }
    static func usd(_ v: Double) -> String {
        (v > 0 ? "+$" : v < 0 ? "−$" : "$") + plain(abs(v), 2)
    }
    static func r(_ v: Double) -> String { (v > 0 ? "+" : v < 0 ? "−" : "") + plain(abs(v), 2) + "R" }
    static func when(_ ms: Double) -> String {
        Date(timeIntervalSince1970: ms / 1000).formatted(.dateTime.day().month(.abbreviated).hour().minute())
    }
}
